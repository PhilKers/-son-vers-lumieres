"""M3 - Detection de signatures musicales (P1 + recalibrage musique reelle v3).

Chaque signature est definie par :
- une fonction evaluate(ctx) qui renvoie une confiance 0..1 ;
- un cooldown (delai minimal entre deux declenchements) ;
- une famille (accent > rythmique > ambiance) pour la priorite future.

Une signature se declenche (event) quand la confiance passe au-dessus d'un
seuil haut ; elle se relache quand elle repasse sous le seuil bas (hysteresis).

Recalibrage v3 (apres test sur musique reelle, Zucchero - Baila) :
- cooldowns rythmiques plus longs (la musique dense faisait tirer kick/snare/
  charley a chaque expiration de cooldown, ~230/min) ;
- crash : vraie montee d'energie des aigus sur 0.5 s (avant, le sustain etait
  toujours valide sur un mastering compresse) ;
- snare_repeat et fill plus stricts ;
- BPM : filtre median sur les dernieres estimations (anti-oscillation 80/120).
"""

import statistics
from collections import deque

TRIG_HIGH = 0.65   # seuil de declenchement
TRIG_LOW = 0.45    # seuil de relachement (hysteresis)


class Context:
    """Vue sur les features courantes + historiques courts."""

    def __init__(self):
        self.f = None                 # features de la frame courante
        self.hist = deque(maxlen=192)  # dernier features (~2.2 s : fenetres fill/pads/voix)
        self.bpm = 0.0
        self.t = 0.0

    def update(self, f, bpm):
        self.f = f
        self.hist.append(f)
        self.bpm = bpm
        self.t = f["t"]

    # --- utilitaires -------------------------------------------------- #
    def onset(self):
        return self.f["onset"]

    def bflux(self, band):
        """Flux (attaque) d'une bande specifique."""
        return self.f.get("bflux", {}).get(band, 0.0)

    def bfn(self, band):
        """Flux de bande normalise par sa mediane recent (>0 = au-dessus)."""
        return self.f.get("bfn", {}).get(band, 0.0)

    def prev_bfn(self, band):
        """Meme valeur a la frame precedente (test de front montant)."""
        if len(self.hist) < 2:
            return 0.0
        return self.hist[-2].get("bfn", {}).get(band, 0.0)

    def rising(self, band):
        """Front montant du flux normalise de la bande."""
        return self.bfn(band) > self.prev_bfn(band)

    def norm(self, band):
        """Energie de la bande normalisee par son maximum recent."""
        return self.f.get("norm", {}).get(band, 0.0)

    def norm_avg(self, band, t_from, t_to):
        """Moyenne de norm(band) entre t_from et t_to secondes dans le passe."""
        n_from, n_to = self.frames(t_from), self.frames(t_to)
        h = list(self.hist)[max(0, len(self.hist) - n_to):max(0, len(self.hist) - n_from)]
        if not h:
            return 0.0
        return sum(f["norm"][band] for f in h) / len(h)

    def ratio(self, band):
        return self.f["band_ratio"].get(band, 0.0)

    def rms(self):
        return self.f["rms"]

    def since_silence(self):
        """Secondes depuis la derniere frame audible (rms > 0.01)."""
        n = 0
        for f in reversed(self.hist):
            if f["rms"] > 0.01:
                break
            n += 1
        return n * 512 / 44100  # nb frames * hop/samplerate

    def frames(self, seconds):
        return int(seconds * 44100 / 512)


# ===================================================================== #
# Signatures
# ===================================================================== #

def ev_kick(ctx):
    """Kick : attaque du sub (front montant, flux sub largement au-dessus)."""
    if ctx.bflux("sub") < 6.0:          # plancher absolu (exclut fuites du snare)
        return 0.0
    if not ctx.rising("sub"):
        return 0.0
    b = ctx.bfn("sub")
    return min(1.0, b / 8.0) if b > 3.0 else 0.0


def ev_snare(ctx):
    """Caisse claire : attaque mid/high, pas d'attaque sub simultanee."""
    if ctx.bfn("sub") > 1.0:
        return 0.0
    if not ctx.rising("mid_high") and not ctx.rising("high"):
        return 0.0
    b = max(ctx.bfn("mid_high"), ctx.bfn("high"))
    return min(1.0, b / 4.0) if b > 2.0 else 0.0


def ev_snare_repeat(ctx):
    """Caisse claire repetitive : >= 4 attaques de snare en < 1.2 s
    (candidat strobe). Strict pour eviter les faux positifs."""
    n = 0
    for f in list(ctx.hist)[-ctx.frames(1.2):]:
        if f.get("snare", 0) > TRIG_HIGH:
            n += 1
    return min(1.0, (n - 3) / 3.0) if n >= 4 else 0.0


def ev_hihat(ctx):
    """Charley ferme : attaque high/air discrete, sans sub."""
    if ctx.bfn("sub") > 1.0:
        return 0.0
    if not ctx.rising("air") and not ctx.rising("high"):
        return 0.0
    b = max(ctx.bfn("high"), ctx.bfn("air"))
    return min(1.0, b / 3.0) if b > 1.2 else 0.0


def ev_crash(ctx):
    """Crash : attaque large bande simultanee (high, air ET mid_high ensemble)
    + niveau d'aigus encore eleve.

    Un kick n'attaque que le sub, un snare le mid/high, un charley l'air :
    seul le crash fait monter toutes les bandes hautes d'un coup."""
    h = list(ctx.hist)[-ctx.frames(0.4):]
    if len(h) < 4:
        return 0.0
    peak = 0.0
    for f in h:
        b = min(f["bfn"]["high"], f["bfn"]["air"], f["bfn"]["mid_high"])
        if b > peak:
            peak = b
    if peak < 6.0:
        return 0.0
    if ctx.norm("air") < 0.4 and ctx.norm("high") < 0.4:
        return 0.0
    return min(1.0, peak / 12.0)


def ev_fill(ctx):
    """Fill de batterie : niveau soutenu de la bande snare (mid_high).

    Pendant un roulement, la bande mid_high reste elevee en continu
    (~0.3 en niveau normalise) au lieu de retomber entre les frappes
    (~0.1). La normalisation adaptative des flux ecrase les attaques
    individuelles d'un roulement : on mesure donc le NIVEAU, pas les
    attaques."""
    h = list(ctx.hist)
    if len(h) < ctx.frames(1.6) + 4:
        return 0.0
    now = [f["norm"]["mid_high"] for f in h[-ctx.frames(0.8):]]
    before = [f["norm"]["mid_high"] for f in h[-ctx.frames(1.6):-ctx.frames(0.8)]]
    lv_now = sum(now) / len(now)
    lv_before = sum(before) / len(before)
    if lv_now < 0.25:
        return 0.0
    if lv_now < lv_before * 2.0:
        return lv_now / 0.6
    return min(1.0, lv_now / 0.35)


def ev_silence(ctx):
    """Silence > 0.6 s."""
    return 1.0 if ctx.rms() < 0.005 and ctx.since_silence() >= 0.6 else 0.0


def ev_pads(ctx):
    """Nappes : energie sustinee sans attaque percussive (ni kick ni snare ni charley)."""
    h = list(ctx.hist)[-ctx.frames(1.5):]
    if len(h) < 8:
        return 0.0
    energy = sum(f["rms"] for f in h) / len(h)
    perc = sum(1 for f in h if f.get("kick", 0) > TRIG_LOW
               or f.get("snare", 0) > TRIG_LOW or f.get("hihat", 0) > TRIG_LOW)
    if perc > 2 or energy < 0.02:
        return 0.0
    return min(1.0, energy * 6.0)


def ev_energy_high(ctx):
    """Energie globale forte et stable (pour ouvrir le wash)."""
    h = list(ctx.hist)[-ctx.frames(2.0):]
    if len(h) < 8:
        return 0.0
    r = sum(f["rms"] for f in h) / len(h)
    return min(1.0, r * 2.2)


def ev_energy_calm(ctx):
    """Morceau calme : faible energie prolongee."""
    h = list(ctx.hist)[-ctx.frames(3.0):]
    if len(h) < 8:
        return 0.0
    r = sum(f["rms"] for f in h) / len(h)
    return 1.0 if r < 0.05 else 0.0


def ev_sidechain(ctx):
    """Pompage sidechain : sub avec creux periodiques apres chaque kick."""
    h = list(ctx.hist)[-ctx.frames(2.0):]
    if len(h) < 32 or ctx.bpm == 0.0:
        return 0.0
    subs = [f["bands"]["sub"] for f in h]
    dips = sum(1 for i in range(1, len(subs) - 1)
               if subs[i] < subs[i - 1] * 0.5 and subs[i] < subs[i + 1] * 0.7)
    return min(1.0, dips / 3.0)


def ev_arp_fast(ctx):
    """Arpege rapide : onsets tres denses, energie mid/high domine."""
    n = sum(1 for f in list(ctx.hist)[-ctx.frames(0.5):] if f["onset"])
    if n < 6:
        return 0.0
    return min(1.0, n / 8.0)


def ev_bass_dominant(ctx):
    """Basses dominantes du spectre."""
    return 1.0 if ctx.ratio("sub") + ctx.ratio("bass") > 0.55 and ctx.rms() > 0.05 else 0.0


def ev_bright_dominant(ctx):
    """Aigus dominants."""
    r = ctx.ratio("high") + ctx.ratio("air")
    return 1.0 if r > 0.45 and ctx.rms() > 0.03 else min(0.5, r)


def ev_bpm_fast(ctx):
    return 1.0 if 135 <= ctx.bpm <= 190 else (0.6 if 120 <= ctx.bpm < 135 else 0.0)


def ev_bpm_slow(ctx):
    return 1.0 if 60 <= ctx.bpm < 90 else 0.0


def ev_voix(ctx):
    """Presence vocale probable : energie mid_low (formantes) sustinee,
    sans energie sub. Le quartile superieur de la fenetre resiste aux
    battements entre formantes et nappes."""
    h = list(ctx.hist)[-ctx.frames(1.0):]
    if len(h) < 8:
        return 0.0
    mids = sorted(f["band_ratio"]["mid_low"] for f in h)
    mid = sum(mids[-max(1, len(mids) // 4):]) / max(1, len(mids) // 4)
    sub = sum(f["band_ratio"]["sub"] for f in h) / len(h)
    if sub > 0.15:
        return 0.0
    return min(1.0, max(0.0, mid - 0.15) * 3.0)


# ===================================================================== #

SIGNATURES = {
    # nom: (fonction, cooldown s, famille)
    # cooldowns v3 : limitent le taux d'emission sur musique dense
    "kick":            (ev_kick,            0.45, "rythmique"),
    "snare":           (ev_snare,           0.40, "rythmique"),
    "snare_repeat":    (ev_snare_repeat,     4.0,  "accent"),
    "hihat":           (ev_hihat,           0.30, "rythmique"),
    "crash":           (ev_crash,            5.0,  "accent"),
    "fill":            (ev_fill,             6.0,  "accent"),
    "silence":         (ev_silence,          1.0,  "ambiance"),
    "pads":            (ev_pads,             3.0,  "ambiance"),
    "energy_high":     (ev_energy_high,       1.0,  "ambiance"),
    "energy_calm":     (ev_energy_calm,       1.0,  "ambiance"),
    "sidechain":       (ev_sidechain,        2.0,  "ambiance"),
    "arp_fast":        (ev_arp_fast,          1.0,  "accent"),
    "bass_dominant":   (ev_bass_dominant,    0.5,  "ambiance"),
    "bright_dominant": (ev_bright_dominant,  0.5,  "ambiance"),
    "bpm_fast":        (ev_bpm_fast,          5.0,  "ambiance"),
    "bpm_slow":        (ev_bpm_slow,          5.0,  "ambiance"),
    "voix":            (ev_voix,             1.0,  "ambiance"),
}


class SignatureEngine:
    """Evalue toutes les signatures, gere hysteresis, cooldowns et evenements."""

    def __init__(self, high=TRIG_HIGH, low=TRIG_LOW):
        self.ctx = Context()
        self.high, self.low = high, low
        self.active = {}      # nom -> confiance courante (si active)
        self.last_trig = {}   # nom -> t du dernier declenchement
        self.events = []      # journal (t, nom, confiance)
        self._bpm_hist = deque(maxlen=5)   # filtre median anti-oscillation
        self._stable_bpm = 0.0
        self._cand_val = None             # candidat de remplacement du BPM
        self._cand_run = 0                # nombre d'estimations consecutives

    def _update_bpm(self, bpm):
        """Filtre median + adoption lente : un ecart > 20 % ne remplace le
        tempo stable qu'apres ~3 s d'estimations consecutives (anti-pollution
        par les fills et transitions)."""
        if bpm > 0:
            self._bpm_hist.append(bpm)
        if not self._bpm_hist:
            return self._stable_bpm
        cand = statistics.median(self._bpm_hist)
        if cand <= 0:
            return self._stable_bpm
        if self._stable_bpm == 0:
            self._stable_bpm = cand
        elif abs(cand - self._stable_bpm) <= 0.2 * self._stable_bpm:
            self._stable_bpm = cand
            self._cand_val, self._cand_run = None, 0
        else:
            if self._cand_val is not None and abs(cand - self._cand_val) <= 0.2 * self._cand_val:
                self._cand_run += 1
            else:
                self._cand_val, self._cand_run = cand, 1
            if self._cand_run >= 32:      # ~3 s d'estimations consecutives
                self._stable_bpm = self._cand_val
                self._cand_val, self._cand_run = None, 0
        return self._stable_bpm

    def process(self, f, bpm):
        """Une frame de features -> liste d'evenements declenches."""
        stable_bpm = self._update_bpm(bpm)
        self.ctx.update(f, stable_bpm)
        f["kick"] = ev_kick(self.ctx)
        f["snare"] = ev_snare(self.ctx)
        f["hihat"] = ev_hihat(self.ctx)
        fired = []
        for name, (fn, cooldown, _fam) in SIGNATURES.items():
            conf = fn(self.ctx)
            active = name in self.active
            trig = False
            if not active and conf >= self.high:
                if self.ctx.t - self.last_trig.get(name, -99.0) >= cooldown:
                    trig = True
            if active:
                if conf < self.low:
                    del self.active[name]
                    fired.append((self.ctx.t, name, conf, "off"))
                else:
                    self.active[name] = conf
            elif trig:
                self.active[name] = conf
                self.last_trig[name] = self.ctx.t
                fired.append((self.ctx.t, name, conf, "on"))
                self.events.append((self.ctx.t, name, conf))
        return fired
