"""M2 - Extraction de features temps réel (Python pur, stdlib uniquement).

Analyse par fenetres glissantes d'un flux mono 44.1 kHz :
- FFT radix-2 iterative (sans numpy)
- energies par bandes (sub, bass, mid_low, mid_high, high, air)
- RMS global, spectral flux global et par bande, onsets a seuil adaptatif
- estimation du tempo par autocorrelation de l'enveloppe d'onsets
- chroma moyen (12 demi-tons) pour la tonalite globale

Chaque appel a process_frame() renvoie un dict de features horodate.
"""

import math
from collections import deque

# --- Bandes de frequences (Hz) ---
BANDS = {
    "sub":       (20, 120),
    "bass":      (120, 250),
    "mid_low":   (250, 2000),
    "mid_high":  (2000, 4000),
    "high":      (4000, 8000),
    "air":       (8000, 16000),
}

# --- Bandes du chroma (12 demi-tons, LA 440) ---
NOTE_FREQS = [440.0 * (2 ** ((n - 9) / 12.0)) for n in range(12)]  # n=9 -> A4


def fft_pow2(re, im):
    """FFT radix-2 iterative in-place. len(re) doit etre une puissance de 2."""
    n = len(re)
    if n & (n - 1):
        raise ValueError("taille de FFT non puissance de 2")
    # permutation bit-reverse
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            re[i], re[j] = re[j], re[i]
            im[i], im[j] = im[j], im[i]
    # papillons
    length = 2
    while length <= n:
        ang = -2.0 * math.pi / length
        step_r, step_i = math.cos(ang), math.sin(ang)
        half = length // 2
        for start in range(0, n, length):
            wr, wi = 1.0, 0.0
            for k in range(half):
                i1, i2 = start + k, start + k + half
                tr = re[i2] * wr - im[i2] * wi
                ti = re[i2] * wi + im[i2] * wr
                re[i2] = re[i1] - tr
                im[i2] = im[i1] - ti
                re[i1] += tr
                im[i1] += ti
                wr, wi = wr * step_r - wi * step_i, wr * step_i + wi * step_r
        length *= 2
    return re, im


def hann(n):
    return [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (n - 1))) for i in range(n)]


class FeatureExtractor:
    """Analyseur a fenetre glissante.

    feed(samples) pousse des echantillons mono;
    process_frame() consomme un hop et renvoie un dict de features,
    ou None si pas assez de donnees.
    """

    def __init__(self, samplerate=44100, win=2048, hop=512):
        self.sr = samplerate
        self.win = win
        self.hop = hop
        self.buf = []
        self.buf_start = 0          # index du 1er echantillon de buf dans le flux
        self.win_func = hann(win)
        # historique pour flux / seuil adaptatif / bpm
        self.prev_mag = None
        self.flux_hist = deque(maxlen=32)          # flux recent
        self.bflux_hist = {b: deque(maxlen=32) for b in BANDS}
        self.env_hist = deque(maxlen=int(6 * samplerate / hop))  # 6 s d'enveloppe
        self.sub_hist = deque(maxlen=int(6 * samplerate / hop))  # 6 s de flux sub
        self.band_hist = {b: deque(maxlen=64) for b in BANDS}
        self.frame_index = 0

    # ------------------------------------------------------------------ #
    def feed(self, samples):
        self.buf.extend(samples)

    def ready(self):
        return len(self.buf) >= self.win

    def frame_time(self):
        return (self.buf_start + self.win / 2) / self.sr

    # ------------------------------------------------------------------ #
    def process_frame(self):
        """Consomme un hop, calcule les features. Renvoie dict ou None."""
        if len(self.buf) < self.win:
            return None
        frame = self.buf[:self.win]
        # FFT fenetree
        re = [frame[i] * self.win_func[i] for i in range(self.win)]
        im = [0.0] * self.win
        fft_pow2(re, im)
        n_bins = self.win // 2
        mag = [math.hypot(re[i], im[i]) for i in range(n_bins)]

        # RMS (sur la fenetre brute)
        rms = math.sqrt(sum(s * s for s in frame) / self.win)

        # energies par bande (puissance, normalisee par nb de bins)
        bin_hz = self.sr / self.win
        bands = {}
        for name, (lo, hi) in BANDS.items():
            i0 = max(1, int(lo / bin_hz))
            i1 = min(n_bins - 1, int(hi / bin_hz))
            e = 0.0
            for i in range(i0, i1 + 1):
                e += mag[i] * mag[i]
            bands[name] = e / max(1, i1 - i0 + 1)

        total = sum(bands.values()) + 1e-12

        # spectral flux (positif seulement) vs fenetre precedente
        # + flux par bande (attaque specifique : kick=sub, snare=mid/high, charley=high/air)
        flux = 0.0
        bflux = {b: 0.0 for b in BANDS}
        if self.prev_mag is not None:
            pos = [mag[i] - self.prev_mag[i] for i in range(n_bins)]
            flux = sum(d for d in pos if d > 0) / n_bins
            for name, (lo, hi) in BANDS.items():
                i0 = max(1, int(lo / bin_hz))
                i1 = min(n_bins - 1, int(hi / bin_hz))
                bflux[name] = sum(d for d in pos[i0:i1 + 1] if d > 0) / max(1, i1 - i0 + 1)
        self.prev_mag = mag

        # seuil adaptatif d'onset : mediane recent + delta, + facteur rms
        self.flux_hist.append(flux)
        med = sorted(self.flux_hist)[len(self.flux_hist) // 2]
        onset = flux > med * 2.5 + 0.02 and flux > 0.01

        # flux par bande normalises par leur mediane recent (robuste au gain)
        for b in BANDS:
            self.bflux_hist[b].append(bflux[b])
        bfn = {}
        for b in BANDS:
            h = self.bflux_hist[b]
            m = sorted(h)[len(h) // 2]
            bfn[b] = (bflux[b] - m) / (m + 0.05)   # plancher absolu anti-division-0

        # enveloppe d'onsets pour le BPM + enveloppe du flux sub (pattern kick)
        self.env_hist.append(1.0 if onset else flux / (med + 1e-9))
        self.sub_hist.append(bflux["sub"])

        # chroma (energie au plus proche demi-ton, harmonique 1 seulement,
        # approximation peu couteuse : bins proches des 12 notes)
        chroma = [0.0] * 12
        for n, f0 in enumerate(NOTE_FREQS):
            i = int(f0 / bin_hz)
            if i < n_bins - 2:
                chroma[n] = sum(mag[i + k] * mag[i + k] for k in (-1, 0, 1))
        ch_tot = sum(chroma) + 1e-12

        # historiques de bandes (normalisation dynamique)
        for b in BANDS:
            self.band_hist[b].append(bands[b])

        f = {
            "t": self.frame_time(),
            "frame": self.frame_index,
            "rms": rms,
            "bands": bands,
            "band_ratio": {b: bands[b] / total for b in bands},
            "norm": {b: bands[b] / (max(h) + 1e-12) for b, h in self.band_hist.items()},
            "flux": flux,
            "bflux": bflux,
            "bfn": bfn,
            "onset": onset,
            "env": list(self.env_hist),
            "chroma": [c / ch_tot for c in chroma],
        }
        # avancer d'un hop
        del self.buf[:self.hop]
        self.buf_start += self.hop
        self.frame_index += 1
        return f

    # ------------------------------------------------------------------ #
    def estimate_bpm(self, min_bpm=70, max_bpm=180, prev=0.0):
        """Tempo par autocorrelation de l'enveloppe de flux sub (pattern kick).

        L'enveloppe d'onsets melange kick/snare/charley et fait emerger de
        fausses periodicites ; le flux sub suit le pattern de kick, battu.
        Renvoie 0.0 si pas de contenu grave exploitable.

        - a priori musical : le score est pondere par une gaussienne
          log-tempo centree sur 110 BPM (un faux attractor pointe, ex.
          120 -> 80, doit etre largement superieur pour l'emporter) ;
        - prev = dernier tempo stable adopte : parmi les lags quasi ex-aequo
          (score >= 80 % du maximum pondere), on prefere le plus proche.
        """
        import math as _m
        env = list(self.sub_hist)
        n = len(env)
        if n < 64:
            return 0.0
        if max(env) < 4.0:               # pas de kick exploitable (fuites exclues)
            return 0.0
        mean = sum(env) / n
        e = [x - mean for x in env]
        fps = self.sr / self.hop
        lag_min = max(2, int(60.0 / max_bpm * fps))
        lag_max = min(n // 2, int(60.0 / min_bpm * fps))
        sigma = _m.log(1.35)
        scores = {}
        best_lag, best_score = 0, 0.0
        for lag in range(lag_min, lag_max + 1):
            s = sum(e[i] * e[i + lag] for i in range(n - lag))
            s /= (n - lag)
            if s <= 0:
                continue
            bpm = 60.0 * fps / lag
            prior = _m.exp(-0.5 * ((_m.log(bpm) - _m.log(110.0)) / sigma) ** 2)
            s *= prior
            scores[lag] = s
            if s > best_score:
                best_score, best_lag = s, lag
        if best_lag == 0:
            return 0.0
        # continuite : privilegier un lag proche du tempo deja adopte
        if prev > 0:
            near = [(scores[lg], lg) for lg in scores
                    if scores[lg] >= 0.8 * best_score]
            near.sort(key=lambda sl: abs(60.0 * fps / sl[1] - prev))
            return 60.0 * fps / near[0][1]
        return 60.0 * fps / best_lag
