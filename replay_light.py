"""Rejoue les evenements d'un journal sur le moteur de mapping (mode demo).

Montre ce que le module aurait envoye a QLC+ sur un morceau deja analyse,
sans QLC+ : les ordres sont imprimes (et comptes par type).

Usage :
    python3 replay_light.py journal4.json
    python3 replay_light.py journal4.json --mapping mapping.json
    python3 replay_light.py journal4.json --debut 0 --fin 60
"""

import json
import sys
import os
import argparse
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mapping import MappingEngine


class FakeClient:
    """Client QLC+ synchrone : chaque ordre est journalise immediatement."""
    def __init__(self):
        self.demo_log = []
        self._t = 0.0
    def send(self, msg):
        self._t += 0.001
        self.demo_log.append((self._t, msg))
    def set_function(self, fid, on):
        self.send(f"QLC+API|setFunctionStatus|{fid}|{1 if on else 0}")
    def set_channel(self, addr, value):
        self.send(f"CH|{addr}|{value}")
    def set_grand_master(self, v):
        self.send(f"GM_VALUE|{v}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("journal")
    ap.add_argument("--mapping", default="mapping.json")
    ap.add_argument("--debut", type=float, default=0.0)
    ap.add_argument("--fin", type=float, default=1e9)
    args = ap.parse_args()

    d = json.load(open(args.journal))
    evs = [e for e in d["events"] if args.debut <= e["t"] <= args.fin]
    if not evs:
        print("aucun evenement dans la fenetre")
        return 1

    client = FakeClient()
    clock = lambda: client._t          # horloge pilotee par le journal

    eng = MappingEngine(client, args.mapping, time_fn=clock)

    t_prev = evs[0]["t"]
    for e in evs:
        t = e["t"]
        # ticks entre deux evenements (20 ms) : timers + rampes + watchdog
        steps = int((t - t_prev) / 0.02)
        for i in range(min(steps, 200)):          # plafonn anti-derive
            eng.time_fn = lambda tt=t_prev + (i + 1) * 0.02: tt
            eng.tick()
        eng.time_fn = lambda tt=t: tt
        eng.on_event(t, e["signature"], e.get("conf", 1.0), "on")
        t_prev = t

    n = len(client.demo_log)
    print(f"{len(evs)} evenements rejoues -> {n} ordres QLC+")
    c = Counter(m.split("|")[0] if "|" in m else m for _, m in client.demo_log)
    print("par type :", dict(c.most_common()))
    fonctions = Counter(m for _, m in client.demo_log
                        if m.startswith("QLC+API|setFunctionStatus"))
    print("fonctions les plus pilotees :")
    for m, k in fonctions.most_common(8):
        print(f"  {k:4d}  {m}")
    strobes = sum(1 for _, m in client.demo_log if m.startswith("CH|21|"))
    print(f"ecritures canal strobe (addr 21) : {strobes} (rampe, norme 4 flashs/s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
