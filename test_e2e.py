"""Test d'integration P0+P1+P2 : la piste synthetique pilote le client QLC+.

Le client est en mode demo (aucun serveur) : tous les ordres produits par le
mapping sont journalises. Verifie que la chaine complete fonctionne :
capture -> features -> signatures -> mapping -> ordres QLC+.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from capture import FileCapture
from features import FeatureExtractor
from signatures import SignatureEngine
from qlc_client import QlcClient, DemoMappingListener

HERE = os.path.dirname(os.path.abspath(__file__))

if not os.path.exists(os.path.join(HERE, "test_piste.wav")):
    os.system(f"python3 {os.path.join(HERE, 'test_synthetic.py')} > /dev/null")

client = QlcClient(demo=True)
listener = DemoMappingListener(client, os.path.join(HERE, "mapping.json"))
client.start()

cap = FileCapture(os.path.join(HERE, "test_piste.wav"))
fx = FeatureExtractor(samplerate=cap.sr)
eng = SignatureEngine()
for block in cap.blocks():
    fx.feed(block)
    while fx.ready():
        f = fx.process_frame()
        bpm = fx.estimate_bpm() if f["frame"] % 8 == 0 else 0
        for (t, name, conf, state) in eng.process(f, bpm):
            listener.on_event(t, name, conf, state)
    listener.tick()
cap.close()
client.stop()

from collections import Counter
orders = Counter()
for _t, msg in client.demo_log:
    orders[msg] += 1

print(f"{len(client.demo_log)} ordres QLC+ generes")
print("Top ordres :")
for msg, n in orders.most_common(8):
    print(f"  {n:4d} x {msg}")

has = lambda s: any(s in m for m in orders)
checks = [
    ("pulse kick envoye (fonction 104)", has("setFunctionStatus|104|")),
    ("flash snare envoye (fonction 105)", has("setFunctionStatus|105|")),
    ("whiteout crash envoye (fonction 107)", has("setFunctionStatus|107|")),
    ("ambiance pads (fonction 102)", has("setFunctionStatus|102|")),
    ("scene silence (fonction 101)", has("setFunctionStatus|101|")),
    ("spot voix (fonction 109)", has("setFunctionStatus|109|")),
]
ok_all = True
print("\n=== VERIFICATIONS E2E ===")
for label, ok in checks:
    print(("  [OK] " if ok else "  [!!] ") + label)
    ok_all = ok_all and ok
print("\nRESULTAT :", "SUCCES" if ok_all else "A AJUSTER")
