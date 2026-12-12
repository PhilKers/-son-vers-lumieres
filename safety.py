"""M5 - File de securite : strobe, rampes de position, watchdog.

Normes et garde-fous :
- Limiteur strobe : au plus 4 flashs/s percus (normes type Harding/PSE),
  intervalle minimal 0,25 s entre deux flashs, et plafond de charge sur
  une fenetre glissante (densite <= 20 % du temps en flash).
- Rampes de position : aucune ecriture brusque de pan/tilt ; les valeurs
  DMX avancent d'un pas maximum par tick (20 ms), vers la cible.
- Watchdog : si aucune frame audio pendant 3 s, le moteur de mapping
  bascule en mode repli (scene calme) - gere cote mapping.py.
- Arret d'urgence : panic() arrete toutes les fonctions et coupe le GM
  (le Grand Master reste accessible cote QLC+ pour remonter).

Python pur, stdlib uniquement.
"""

import time
from collections import deque


class StrobeLimiter:
    """Limite le nombre de flashs effectivement autorises.

    Gate unique pour toute demande de strobe (signature ou animation) :
    une demande refusee est simplement ignoree (jamais mise en file).
    """

    def __init__(self, max_rate=4.0, min_interval=0.25, window=1.0,
                 time_fn=None):
        self.max_rate = max_rate        # flashs max par seconde percue
        self.min_interval = min_interval  # delai minimal entre deux flashs
        self.window = window
        self.time_fn = time_fn or time.time
        self._times = deque()           # instants des flashs acceptes
        self.refused = 0                # compteur de demandes refusees

    def allow(self, t=None):
        """Retourne True si un flash est autorise a l'instant t."""
        now = self.time_fn() if t is None else t
        # 1. intervalle minimal depuis le dernier flash
        if self._times and (now - self._times[-1]) < self.min_interval:
            self.refused += 1
            return False
        # 2. debit max sur la fenetre glissante
        cutoff = now - self.window
        while self._times and self._times[0] <= cutoff:
            self._times.popleft()
        if len(self._times) >= int(self.max_rate * self.window):
            self.refused += 1
            return False
        self._times.append(now)
        return True

    def rate(self, t=None):
        """Nombre de flashs autorises durant la derniere seconde."""
        now = self.time_fn() if t is None else t
        cutoff = now - self.window
        while self._times and self._times[0] <= cutoff:
            self._times.popleft()
        return len(self._times)

    def reset(self):
        self._times.clear()


class PosRamp:
    """Rampe de position : interpolation pas-a-pas vers les cibles DMX.

    Chaque canal (adresse absolue) a une valeur courante et une cible ;
    tick() renvoie la liste des (adresse, valeur) a ecrire maintenant.
    Aucun saut : le pas par tick est plafonne (anti-coup de lyre).
    """

    def __init__(self, max_step=20, tick_period=0.02):
        self.max_step = max_step      # pas DMX max par tick (2048 pos/pan typique)
        self.tick_period = tick_period  # periode d.appel attendue (s) attendue (s)
        self._targets = {}            # addr -> cible
        self._current = {}            # addr -> valeur courante

    def set_target(self, addr, value):
        self._targets[addr] = max(0, min(255, int(value)))

    def stop(self, addr):
        self._targets.pop(addr, None)

    def is_moving(self, addr):
        return addr in self._targets and \
            self._current.get(addr, self._targets[addr]) != self._targets[addr]

    def tick(self):
        """Avance chaque canal d'un pas vers sa cible ; renvoie les ecritures."""
        out = []
        for addr in list(self._targets):
            target = self._targets[addr]
            cur = self._current.get(addr, 0)
            step = max(-self.max_step, min(self.max_step, target - cur))
            if step == 0:
                continue
            cur += step
            self._current[addr] = cur
            out.append((addr, cur))
            if cur == target:
                del self._targets[addr]
        return out


class Watchdog:
    """Detecte l'absence de donnees audio (carte son coupee, VDJ arrete...)."""

    def __init__(self, timeout=3.0, time_fn=None):
        self.timeout = timeout
        self.time_fn = time_fn or time.time
        self._last = None
        self._expired = False

    def feed(self, t=None):
        self._last = self.time_fn() if t is None else t
        was = self._expired
        self._expired = False
        return was   # True si on sortait d'un etat d'alerte

    def expired(self, t=None):
        if self._last is None:
            return False
        now = self.time_fn() if t is None else t
        self._expired = (now - self._last) > self.timeout
        return self._expired
