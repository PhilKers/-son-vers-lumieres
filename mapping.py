"""M4 - Moteur de regles : signature -> actions QLC+ (couches + priorites).

Etend DemoMappingListener (P2) avec :

Couches superposees (priorite accent > rythme > ambiance) :
  - une couche haute active suspend temporairement les fonctions "hold"
    des couches basses ; elles sont restaurees au relachement ;
  - le Grand Master applique est celui de la couche active la plus haute.

Actions par regle (mapping.json, format v2) :
  function   : ID de fonction QLC+ a lancer/arreter ;
  mode       : "hold" (tant que la signature est active) ou "trigger" ;
  duration   : duree d'un trigger (s) ;
  layer      : "accent" / "rhythm" / "ambiance" ;
  gm         : Grand Master pendant l'activation (restaure apres) ;
  speed      : "bpm"    -> un pas de chaser par temps (noire)
               "bpm*2"  -> un pas par croche (deux fois plus vite)
               "bpm/2"  -> un pas toutes les deux noires
               Le message utilise la config speed_message (ex.
               "QLC+API|setFunctionSpeed|{fid}|{ms}"). La vitesse est
               rafraichie automatiquement si le BPM change pendant que
               la fonction est active ;
  anim       : animation par ecriture directe de canaux, gatee par la securite :
     {"type": "pulse",  "channels": [{"addr": 41, "value": 255, "rest": 0}]}
     {"type": "sweep",  "channels": [{"addr": 1, "to": 200}, ...], "duration": 1.5}
     {"type": "strobe", "channels": [{"addr": 21, "hi": 255, "lo": 0}],
                       "rate": 4, "duration": 0.5}   (-> limiteur strobe M5)
     {"type": "snap",   "channels": [{"addr": 5, "value": 128}]}

Securite (M5) integree :
  - toute anim "strobe" passe par StrobeLimiter (<= 4 flashs/s percus) ;
  - toutes les ecritures de canaux passent par PosRamp (pas de saut pan/tilt) ;
  - Watchdog : sans frame audio pendant timeout s -> repli "calme"
    (fonction fallback + GM reduit), avec retour a la normale des que
    l'audio revient ;
  - panic() : arret d'urgence (stop de toutes les fonctions + GM 0).

Le fichier reste compatible avec l'ancien format plat P2
{signature: {"function": "12", "mode": "trigger"}} : il est alors
interprete comme "rules" avec les couches par defaut.

Python pur, stdlib uniquement.
"""

import json
import time

from safety import StrobeLimiter, PosRamp, Watchdog

LAYER_ORDER = ["accent", "rhythm", "ambiance"]
DEFAULT_LAYERS = {"accent": 30, "rhythm": 20, "ambiance": 10}


class MappingEngine:
    """Consomme les evenements de signatures et produit les ordres QLC+."""

    def __init__(self, client, mapping_file="mapping.json", time_fn=None,
                 log=None):
        self.client = client
        self.time_fn = time_fn or time.time
        self.log = log or (lambda *a: None)

        with open(mapping_file) as fh:
            data = json.load(fh)
        if "rules" in data or "fallback" in data:
            self.config = data
            self.rules = data.get("rules", {})
        else:                       # ancien format plat (P2)
            self.config = {}
            self.rules = data

        self.layers = self.config.get("layers", DEFAULT_LAYERS)
        self.fallback = self.config.get(
            "fallback", {"function": None, "gm": 40, "timeout": 3.0})
        self.speed_message = self.config.get("speed_message")

        self.strobe = StrobeLimiter(
            **self.config.get("strobe", {}),
            time_fn=self.time_fn)
        rc = dict(self.config.get("ramp", {}))
        if "tick" in rc:                       # compat nom de cle
            rc["tick_period"] = rc.pop("tick")
        self.ramp = PosRamp(**rc)
        self.watchdog = Watchdog(timeout=self.fallback.get("timeout", 3.0),
                                 time_fn=self.time_fn)

        self._timers = []          # (deadline, callback)
        self._active_hold = {}     # layer -> signature (fonction hold lancee)
        self._active_gm = {}       # layer -> gm demande
        self._default_gm = self.config.get("default_gm", 255)
        self._suspended = []       # couches basses suspendues par un accent
        self._panic = False
        self._in_fallback = False
        self._bpm = 0.0
        self._speed_sent = {}     # regle -> dernier ms envoye
        self._fn_state = {}       # fid -> etat suppose (True/False)
        self.ordered = 0           # compteur d'ordres emis

    # ------------------------------------------------------------- util
    def _set_function(self, fid, on):
        """setFunctionStatus sans doublon : n'emet que si l'etat change."""
        if fid is None:
            return
        if self._fn_state.get(fid) == on:
            return
        self._fn_state[fid] = on
        self.client.set_function(fid, on)
        self.ordered += 1

    def _send(self, msg):
        self.client.send(msg)
        self.ordered += 1

    def _now(self):
        return self.time_fn()

    # --------------------------------------------------------- Grand Master
    def _apply_gm(self):
        """GM de la couche active la plus haute, sinon GM par defaut."""
        if self._panic:
            return
        for layer in LAYER_ORDER:
            if layer in self._active_gm:
                self._send(f"GM_VALUE|{int(self._active_gm[layer])}")
                return
        if not self._in_fallback:
            self._send(f"GM_VALUE|{self._default_gm}")

    # ------------------------------------------------------------ couches
    def _suspend_lower(self, layer):
        """Suspend les fonctions hold des couches moins prioritaires."""
        self._suspended = []
        for low in LAYER_ORDER[LAYER_ORDER.index(layer) + 1:]:
            sig = self._active_hold.get(low)
            if sig:
                rule = self.rules.get(sig, {})
                fid = rule.get("function")
                if fid:
                    self._set_function(fid, False)
                    self.ordered += 1
                self._suspended.append(low)

    def _restore_suspended(self):
        for low in self._suspended:
            sig = self._active_hold.get(low)
            if sig:
                fid = self.rules.get(sig, {}).get("function")
                if fid:
                    self._set_function(fid, True)
                    self.ordered += 1
        self._suspended = []

    def _has_accent(self):
        return bool(self._active_gm.get("accent")) or \
            bool(self._active_hold.get("accent")) or bool(self._suspended)

    # ------------------------------------------------------------ anime
    def _anim_channels(self, rule):
        now = self._now()
        anim = rule.get("anim")
        if not anim:
            return
        kind = anim.get("type")
        for ch in anim.get("channels", []):
            addr = ch["addr"]
            if kind == "snap":
                self.ramp.set_target(addr, ch.get("value", 255))
            elif kind == "pulse":
                self.ramp.set_target(addr, ch.get("value", 255))
                self._timers.append((now + rule.get("duration", 0.1),
                                     lambda a=addr, r=ch.get("rest", 0):
                                     self.ramp.set_target(a, r)))
            elif kind == "sweep":
                self.ramp.set_target(addr, ch.get("to", 255))
                self._timers.append((now + anim.get("duration", 1.0),
                                     lambda a=addr: self.ramp.stop(a)))
            elif kind == "strobe":
                self._timers.append((now + anim.get("duration", 0.5),
                                     lambda a=addr, r=ch.get("lo", 0):
                                     self.ramp.set_target(a, r)))
        if kind == "strobe":
            self._strobe_run(anim)

    def _strobe_run(self, anim):
        """Planifie les flashs d'une anim strobe, gate par le limiteur."""
        now = self._now()
        rate = min(anim.get("rate", 4), self.strobe.max_rate)
        n = max(1, int(rate * anim.get("duration", 0.5)))
        period = max(1.0 / rate, self.strobe.min_interval)
        hi = anim.get("channels", [{}])[0].get("hi", 255)
        addrs = [c["addr"] for c in anim.get("channels", [])]
        for i in range(n):
            t_flash = now + i * period
            def flash(tf=t_flash, hi=hi, addrs=addrs):
                if self.strobe.allow(tf):
                    for a in addrs:          # direct : un flash doit claquer
                        self.ramp.stop(a)    # (hors rampe anti-coup pan/tilt)
                        self.client.set_channel(a, hi)
                        self.ordered += 1
                    lo = anim.get("channels", [{}])[0].get("lo", 0)
                    self._timers.append((tf + 0.05,
                                         lambda addrs=addrs, lo=lo:
                                         [self.client.set_channel(a, lo)
                                          for a in addrs]))
            self._timers.append((t_flash, flash))

    # -------------------------------------------------------------- speed
    def _speed_factor(self, spec):
        """"bpm" -> 1, "bpm*2" -> 2, "bpm/2" -> 0.5 ; None si non géré."""
        if not isinstance(spec, str) or not spec.startswith("bpm"):
            return None
        rest = spec[3:].strip()
        if not rest:
            return 1.0
        for sep in ("*", "/"):
            if rest.startswith(sep):
                try:
                    v = float(rest[1:])
                    return v if sep == "*" else 1.0 / v
                except ValueError:
                    return None
        return None

    def _apply_speed(self, rule, name=None):
        """Envoie la consigne de vitesse du chaser au tempo detecte."""
        if not self.speed_message or self._bpm <= 0:
            return
        factor = self._speed_factor(rule.get("speed"))
        if factor is None:
            return
        ms = int(round(60000.0 / (self._bpm * factor)))
        key = name or id(rule)
        if self._speed_sent.get(key) == ms:
            return                      # pas de changement de tempo
        self._speed_sent[key] = ms
        msg = self.speed_message.replace("{fid}", str(rule["function"])) \
                                .replace("{ms}", str(ms))
        self._send(msg)

    # ---------------------------------------------------------- interface
    def on_frame(self, f, bpm=0.0):
        """A appeler pour chaque frame audio (watchdog + BPM pour les speed)."""
        prev_bpm = self._bpm
        self._bpm = bpm or self._bpm
        # tempo change -> rafraichir la vitesse des fonctions actives
        if self._bpm > 0 and self._bpm != prev_bpm:
            for layer, sig in self._active_hold.items():
                rule = self.rules.get(sig)
                if rule and rule.get("speed"):
                    self._apply_speed(rule, name=sig)
        if self._panic:
            return
        if self.watchdog.feed():
            # retour de l'alerte : remonter le GM, couper le repli
            self._in_fallback = False
            fid = self.fallback.get("function")
            if fid:
                self._set_function(fid, False)
                self.ordered += 1
            self._apply_gm()
            self.log("watchdog : retour de l'audio")

    def on_event(self, t, name, conf, state):
        if self._panic or (self._in_fallback and state == "on"):
            return
        rule = self.rules.get(name)
        if not rule:
            return
        fid = rule.get("function")
        layer = rule.get("layer", "rhythm")
        if state == "on":
            gm = rule.get("gm")
            if gm is not None:
                self._active_gm[layer] = gm
            if rule.get("mode", "trigger") == "hold":
                self._active_hold[layer] = name
            # priorite : un accent suspend les couches basses
            if layer == "accent":
                self._suspend_lower(layer)
            if fid:
                self._set_function(fid, True)
                self.ordered += 1
                self._apply_speed(rule, name=name)
            self._anim_channels(rule)
            if gm is not None:
                self._apply_gm()
            dur = rule.get("duration")
            if rule.get("mode", "trigger") == "trigger" and dur:
                def off(fid=fid, name=name, layer=layer):
                    self._release(name, fid, layer, rule)
                self._timers.append((self._now() + dur, off))
        else:
            self._release(name, fid, layer, rule)

    def _release(self, name, fid, layer, rule):
        self._speed_sent.pop(name, None)
        if rule.get("mode", "trigger") == "hold":
            self._active_hold.pop(layer, None)
        if fid:
            if layer not in self._suspended:   # sinon deja arrete par suspension
                self._set_function(fid, False)
                self.ordered += 1
        if rule.get("gm") is not None:
            self._active_gm.pop(layer, None)
        if layer == "accent":
            self._restore_suspended()
        if rule.get("gm") is not None or layer == "accent":
            self._apply_gm()

    # ---------------------------------------------------------------- tick
    def tick(self):
        """A appeler periodiquement (>= 20 ms) : timers, rampes, watchdog."""
        now = self._now()
        due = [x for x in self._timers if x[0] <= now]
        if due:
            self._timers = [x for x in self._timers if x[0] > now]
            for _, cb in sorted(due, key=lambda x: x[0]):
                cb()
        for addr, value in self.ramp.tick():
            self.client.set_channel(addr, value)
            self.ordered += 1
        if not self._panic and self.watchdog.expired(now):
            self._enter_fallback()

    def _enter_fallback(self):
        if self._in_fallback:
            return
        self._in_fallback = True
        # tout couper, puis repli calme
        for layer, sig in list(self._active_hold.items()):
            fid = self.rules.get(sig, {}).get("function")
            if fid:
                self._set_function(fid, False)
                self.ordered += 1
        self._active_hold.clear()
        self._active_gm.clear()
        self._suspended = []
        gm = self.fallback.get("gm", 40)
        self._send(f"GM_VALUE|{gm}")
        fid = self.fallback.get("function")
        if fid:
            self._set_function(fid, True)
            self.ordered += 1
        self.log("watchdog : plus d'audio, repli calme")

    # ---------------------------------------------------------- fin morceau
    def finish(self):
        """Fin de la chanson (ou du module) : remise au silence des lyres.

        - arrete toutes les fonctions hold actives (ambiance, rythme) ;
        - remet les canaux animes a leur valeur de repos (rest/lo/0) ;
        - applique la config "fin_morceau" du mapping.json :
            {"gm": 0}               -> blackout (defaut) ;
            {"gm": 60, "function": "101"} -> allume une scene de repos a 60 % ;
            {"gm": -1}              -> ne touche pas au Grand Master.
        """
        if self._panic:
            return
        # 1. stop des fonctions hold actives
        for layer, sig in list(self._active_hold.items()):
            fid = self.rules.get(sig, {}).get("function")
            if fid:
                self._set_function(fid, False)
                self.ordered += 1
        self._active_hold.clear()
        self._active_gm.clear()
        self._suspended = []
        # 2. canaux animes -> repos
        for rule in self.rules.values():
            anim = rule.get("anim")
            if not anim:
                continue
            for ch in anim.get("channels", []):
                rest = ch.get("rest", ch.get("lo", 0))
                self.ramp.stop(ch["addr"])
                self.client.set_channel(ch["addr"], rest)
                self.ordered += 1
        # 3. application de la config fin_morceau
        fin = self.config.get("fin_morceau", {})
        gm = fin.get("gm", 0)
        if gm is not None and gm >= 0:
            self._send(f"GM_VALUE|{int(gm)}")
        fid = fin.get("function")
        if fid:
            self._set_function(fid, True)
            self.ordered += 1
        # 4. laisse les rampes redescendre
        now = self._now()
        deadline = now + 1.0
        while self._now() < deadline:
            moved = self.ramp.tick()
            for addr, value in moved:
                self.client.set_channel(addr, value)
                self.ordered += 1
            if not moved:
                break
        self.log("fin de morceau : lyres au silence")

    # -------------------------------------------------------------- panic
    def panic(self):
        """Arret d'urgence : stop de toutes les fonctions, GM a 0."""
        self._panic = True
        self._fn_state = {}        # force le renvoi de tous les ordres
        for sig, rule in self.rules.items():
            fid = rule.get("function")
            if fid:
                self._set_function(fid, False)
                self.ordered += 1
        self._send("GM_VALUE|0")
        self.log("PANIC : arret d'urgence")

    def release_panic(self):
        self._panic = False
        self._apply_gm()
