"""Debug rapide : statistiques par seconde.

Remplacez CHEMIN par votre fichier (WAV, ou FLAC si soundfile est installe)
pour calibrer les seuils sur de la vraie musique.
"""

import os
import sys
import collections

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from capture import FileCapture
from features import FeatureExtractor

CHEMIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_piste.wav")

cap = FileCapture(CHEMIN)
fx = FeatureExtractor(samplerate=cap.sr)
sec = collections.defaultdict(lambda: {"onset": 0, "n": 0, "rms": 0.0,
                                       "subfx": 0.0, "midfx": 0.0})
for block in cap.blocks():
    fx.feed(block)
    while fx.ready():
        f = fx.process_frame()
        s = int(f["t"])
        d = sec[s]
        d["n"] += 1
        d["onset"] += 1 if f["onset"] else 0
        d["rms"] += f["rms"]
        d["subfx"] = max(d["subfx"], f["bflux"]["sub"])
        d["midfx"] = max(d["midfx"], f["bflux"]["mid_high"])
print("s | onset/s | rms  | max subflux | max midflux")
for s in sorted(sec):
    d = sec[s]
    print(f"{s:2d} | {d['onset']:7d} | {d['rms']/d['n']:.3f} | {d['subfx']:.4f}     | {d['midfx']:.4f}")
