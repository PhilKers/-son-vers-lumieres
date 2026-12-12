"""Test P2 : client WebSocket QLC+ contre le serveur simule."""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from qlc_client import QlcClient, DemoMappingListener
from mock_qlc_server import MockQlcServer

checks = []
ok_all = True

srv = MockQlcServer(port=9999)
srv.start()
time.sleep(0.3)

client = QlcClient("127.0.0.1", 9999, demo=False, poll_interval=99)
client.start()
connected = client.wait_connected(3.0)
checks.append(("connexion WebSocket etablie", connected))

client.request_functions_list()
t0 = time.time()
while not client.functions and time.time() - t0 < 3:
    time.sleep(0.05)
checks.append(("liste des fonctions recue et cachee",
               any(fid == "101" for fid, _ in client.functions)))

client.set_function("104", True)
client.set_channel(421, 200)
client.set_grand_master(180)
t0 = time.time()
while len(srv.received) < 5 and time.time() - t0 < 3:
    time.sleep(0.05)
time.sleep(0.3)

def recv_texts():
    return list(srv.received)

checks.append(("setFunctionStatus recu",
               "QLC+API|setFunctionStatus|104|1" in recv_texts()))
checks.append(("CH canal absolu recu", "CH|421|200" in recv_texts()))
checks.append(("Grand Master recu", "GM_VALUE|180" in recv_texts()))

before = len(recv_texts())
for v in range(256):
    client.set_channel(421, v)
time.sleep(0.3)
ch_trames = [m for m in recv_texts()[before:] if m.startswith("CH|421|")]
checks.append((f"coalescence des canaux ({len(ch_trames)} trames pour 256 ecritures)",
               len(ch_trames) < 30))

listener = DemoMappingListener(client, os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "mapping.json"))

before = len(recv_texts())
listener.on_event(10.0, "kick", 0.9, "on")
listener.on_event(10.0, "pads", 0.9, "on")
listener.on_event(10.5, "pads", 0.3, "off")
listener.on_event(10.6, "crash", 0.9, "on")
t0 = time.time()
while time.time() - t0 < 3:
    listener.tick()
    if len(recv_texts()) - before >= 5:
        break
    time.sleep(0.02)
time.sleep(0.3)
msgs = recv_texts()[before:]

checks.append(("kick -> fonction 104 ON",
               "QLC+API|setFunctionStatus|104|1" in msgs))
checks.append(("pads (hold) -> 102 ON puis OFF",
               "QLC+API|setFunctionStatus|102|1" in msgs
               and "QLC+API|setFunctionStatus|102|0" in msgs))
checks.append(("kick trigger -> arret automatique 104 OFF",
               "QLC+API|setFunctionStatus|104|0" in msgs))
checks.append(("crash -> fonction 107 ON",
               "QLC+API|setFunctionStatus|107|1" in msgs))

client.stop()
srv.stop_flag.set()

print("\n=== VERIFICATIONS P2 ===")
for label, ok in checks:
    print(("  [OK] " if ok else "  [!!] ") + label)
    ok_all = ok_all and ok
print("\nRESULTAT :", "SUCCES" if ok_all else "A AJUSTER")
