"""Tests P4 : detection de peripherique, boucle live, chaine 48 kHz.

La boucle live est testee via FileCapture (pas de carte son dans le bac a
sable) : live_loop est factorisee pour accepter n'importe quelle capture.
La chaine 48 kHz valide le cas Virtual DJ (VB-CABLE sort en 48 kHz).
"""

import json
import os
import struct
import sys
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from capture import FileCapture, find_device
from features import FeatureExtractor
from signatures import SignatureEngine
from mapping import MappingEngine

ok = True
def check(name, cond):
    global ok
    print(("SUCCES " if cond else "ECHEC ") + name)
    ok = ok and cond


# ---------------------------------------------------------------- test 1
# find_device : detection du cable virtuel par nom
DEVS = [
    {"name": "Realtek(R) Audio", "max_input_channels": 2, "default_samplerate": 48000},
    {"name": "CABLE Output (VB-Audio Virtual Cable)", "max_input_channels": 2,
     "default_samplerate": 48000, "index": 5},
    {"name": "CABLE Input (VB-Audio Virtual Cable)", "max_input_channels": 0,
     "default_samplerate": 48000},
]
found = find_device(DEVS, "CABLE Output")
check("detection : trouve CABLE Output", found is not None and found["index"] == 5)
check("detection : insensible a la casse",
      find_device(DEVS, "cable output") is not None)
check("detection : absent -> None", find_device(DEVS, "BlackHole") is None)
check("detection : Input non confondu avec Output",
      find_device(DEVS, "CABLE Output")["name"].startswith("CABLE Output"))

# ---------------------------------------------------------------- test 2
# piste synthetique 48 kHz, kicks toutes les 0,5 s (120 BPM) : chaine VDJ
SR = 48000
path48 = "test_piste_48k.wav"
if not os.path.exists(path48):
    with wave.open(path48, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        for i in range(int(SR * 12)):          # 12 s
            t = i / SR
            v = 0.0
            if t < 0.05:                       # silence au debut
                v = 0.0
            for k in range(1, 25):             # kicks toutes les 0,5 s
                t0 = 0.5 * k
                if 0 <= t - t0 < 0.05:
                    v += 0.9 * (1 - (t - t0) / 0.05) * (0.02 + 0.98 * (1 - (t - t0) / 0.05))
            s = max(-1.0, min(1.0, v))
            w.writeframes(struct.pack("<hh", int(s * 32000), int(s * 32000)))

cap = FileCapture(path48)
fx = FeatureExtractor(samplerate=cap.sr)
eng = SignatureEngine()
kicks = 0
for block in cap.blocks():
    fx.feed(block)
    while fx.ready():
        f = fx.process_frame()
        bpm = fx.estimate_bpm(prev=eng.ctx.bpm) if f["frame"] % 8 == 0 else 0
        fired = eng.process(f, bpm)
        kicks += sum(1 for (_, n, _, st) in fired if n == "kick" and st == "on")
cap.close()
check(f"48 kHz : frequence lue depuis le fichier ({cap.sr} Hz)", cap.sr == 48000)
check("48 kHz : kicks detectes", kicks >= 15)
bpm_final = eng.ctx.bpm
check(f"48 kHz : BPM ~120 (obtenu {bpm_final:.0f})", 105 <= bpm_final <= 135)

# ---------------------------------------------------------------- test 3
# live_loop : boucle temps reel factorisee, pilotage QLC+ demo, fin propre
from main import live_loop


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


class Cap:
    """FileCapture avec device_name, comme DeviceCapture."""
    def __init__(self, path):
        self._c = FileCapture(path)
        self.sr = self._c.sr
        self.channels = self._c.channels
        self.device_name = "test"
    def blocks(self):
        return self._c.blocks()
    def close(self):
        self._c.close()


TEST_MAPPING = {
    "default_gm": 255,
    "fallback": {"function": "101", "gm": 40, "timeout": 3.0},
    "fin_morceau": {"gm": 0},
    "rules": {
        "kick": {"function": "4", "mode": "trigger", "duration": 0.1,
                 "layer": "rhythm"},
        "energy_high": {"function": "3", "mode": "hold", "layer": "ambiance",
                        "speed": "bpm"},
        "crash": {"function": "7", "mode": "trigger", "duration": 0.2,
                  "layer": "accent",
                  "anim": {"type": "strobe", "rate": 4, "duration": 0.4,
                           "channels": [{"addr": 21, "hi": 255, "lo": 0}]}},
    },
}
with open("test_mapping_p4.json", "w") as fh:
    json.dump(TEST_MAPPING, fh)

client = FakeClient()
eng_map = MappingEngine(client, "test_mapping_p4.json")
frames = live_loop(Cap(path48), verbose=False, listener=eng_map,
                   stop_after=8.0)
msgs = [m for _, m in client.demo_log]
check("live_loop : frames analysees", frames > 100)
check("live_loop : ordres QLC+ emis", len(msgs) > 5)
check("live_loop : kicks pilotes (fonction 4)",
      any(m == "QLC+API|setFunctionStatus|4|1" for m in msgs))
check("live_loop : extinction propre en fin de boucle (GM 0)",
      "GM_VALUE|0" in msgs)
os.remove("test_mapping_p4.json")
os.remove(path48)

print()
print("SUCCES" if ok else "ECHEC")
sys.exit(0 if ok else 1)
