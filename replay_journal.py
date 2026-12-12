"""Rejoue la detection des signatures sur un journal JSON existant.

Le journal (v3+) contient rms, bands, bflux, bfn, onset par frame : il suffit
de reconstruire band_ratio et norm (depuis l'historique de bandes) pour
reevaluer les signatures exactement comme en direct.

Usage : python3 replay_journal.py journal2.json [fenetre debut-fin]
"""

import json
import sys
import os
from collections import deque, Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from signatures import SignatureEngine

path = sys.argv[1]
lo = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
hi = float(sys.argv[3]) if len(sys.argv) > 3 else 1e9

d = json.load(open(path))
feats = [f for f in d["features"] if lo <= f["t"] <= hi]

eng = SignatureEngine()
band_hist = {b: deque(maxlen=64) for b in
             ("sub", "bass", "mid_low", "mid_high", "high", "air")}

for f in feats:
    bands = f["bands"]
    total = sum(bands.values()) + 1e-12
    for b in band_hist:
        band_hist[b].append(bands[b])
    frame = {
        "t": f["t"],
        "rms": f["rms"],
        "bands": bands,
        "band_ratio": {b: bands[b] / total for b in bands},
        "norm": {b: bands[b] / (max(h) + 1e-12) for b, h in band_hist.items()},
        "flux": f["flux"],
        "bflux": f["bflux"],
        "bfn": f["bfn"],
        "onset": f["onset"],
    }
    # bpm : le journal stocke le bpm stable ; on le re-medianne a l'identique
    eng.process(frame, f["bpm"])

events = eng.events
print(f"rejeu de {lo:.0f} a {min(hi, feats[-1]['t']):.0f} s : {len(events)} evenements")
c = Counter(e[1] for e in events)
for k, n in c.most_common():
    print(f"  {n:4d}  {k}")
print()
for sig in ("kick", "snare", "hihat", "crash", "fill", "snare_repeat"):
    ts = sorted(e[0] for e in events if e[1] == sig)
    iv = [round(ts[i + 1] - ts[i], 2) for i in range(len(ts) - 1)]
    if iv:
        med = sorted(iv)[len(iv) // 2]
        print(f"{sig:13s} {len(ts):3d} events, intervalle median {med:.2f}s ({60/med:.0f}/min)")
    else:
        print(f"{sig:13s} {len(ts):3d} events")
print()
print("bpm final rejoue :", round(eng.ctx.bpm, 1))
