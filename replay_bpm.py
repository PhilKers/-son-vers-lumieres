"""Rejoue la chaine complete d'estimation BPM sur un journal (validation hors ligne).

Reconstruit l'historique de flux sub depuis le journal (bflux.sub par frame),
relance estimate_bpm toutes les 8 frames avec continuite prev=stable, et
applique l'adoption lente du moteur. Compare au BPM enregistre.

Usage : python3 replay_bpm.py journal3.json
"""

import json
import sys
import os
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from features import FeatureExtractor
from signatures import SignatureEngine

path = sys.argv[1]
d = json.load(open(path))
feats = d["features"]

fx = FeatureExtractor()
fx.sub_hist = deque(maxlen=int(6 * 44100 / 512))
eng = SignatureEngine()

prev = None
changes = []
for f in feats:
    fx.sub_hist.append(f["bflux"]["sub"])
    bpm = fx.estimate_bpm(prev=eng.ctx.bpm) if int(f["t"] / (512 / 44100)) % 8 == 0 else 0
    # approximation : appeler toutes les 8 frames via l'index de temps
    stable = eng._update_bpm(bpm)
    eng.ctx.bpm = stable
    if eng.ctx.bpm != prev:
        changes.append((round(f["t"], 1), round(eng.ctx.bpm, 1)))
        prev = eng.ctx.bpm

print("changements de BPM rejoues avec la nouvelle estimation :")
for t, b in changes:
    print(f"  {t:6.1f}s -> {b}")
print()
print("BPM final rejoue :", round(eng.ctx.bpm, 1))
