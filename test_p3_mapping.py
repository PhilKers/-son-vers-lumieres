"""Tests M4 (P3) : moteur de mapping en couches, sur client QLC+ demo.

Horloge simulee pour un test deterministe.
"""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mapping import MappingEngine


class FakeClient:
    """Client QLC+ synchrone : chaque ordre est journalise immediatement."""
    def __init__(self):
        self.demo_log = []          # (temps, message)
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

# Mapping de test ecrit sur disque (fonctions fictives 1xx, canaux courts)
TEST_MAPPING = {
    "default_gm": 255,
    "speed_message": "QLC+API|setFunctionSpeed|{fid}|{ms}",
    "fallback": {"function": "101", "gm": 40, "timeout": 3.0},
    "rules": {
        "pads":   {"function": "102", "mode": "hold", "layer": "ambiance", "gm": 120},
        "kick":   {"function": "104", "mode": "trigger", "duration": 0.5,
                   "layer": "rhythm",
                   "anim": {"type": "pulse", "duration": 0.5,
                            "channels": [{"addr": 41, "value": 255, "rest": 0}]}},
        "crash":  {"function": "107", "mode": "trigger", "duration": 0.2,
                   "layer": "accent",
                   "anim": {"type": "strobe", "rate": 6, "duration": 1.0,
                            "channels": [{"addr": 21, "hi": 255, "lo": 0}]}},
        "fill":   {"function": "108", "mode": "trigger", "duration": 0.3,
                   "layer": "accent"},
        "sidechain": {"function": "112", "mode": "hold", "layer": "rhythm",
                      "speed": "bpm"},
        "energy_high": {"function": "103", "mode": "hold", "layer": "ambiance",
                        "speed": "bpm*2"},
    },
}
with open("test_mapping_tmp.json", "w") as fh:
    import json
    json.dump(TEST_MAPPING, fh)


class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t


clock = Clock()
ok = True
def check(name, cond):
    global ok
    print(("SUCCES " if cond else "ECHEC ") + name)
    ok = ok and cond

def orders(client):
    return [m for _, m in client.demo_log]

# ---------------------------------------------------------------- test 1
# couches : un accent suspend l'ambiance, restauree au relachement
client = FakeClient()
eng = MappingEngine(client, "test_mapping_tmp.json", time_fn=clock)
eng.on_event(0.0, "pads", 1.0, "on")          # ambiance ON, GM 120
eng.on_event(1.0, "crash", 0.9, "on")          # accent ON -> suspend pads
eng.on_event(1.4, "crash", 0.3, "off")        # accent OFF -> restaure pads
o = orders(client)
check("couches : pads ON", o.count("QLC+API|setFunctionStatus|102|1") >= 1)
check("couches : accent coupe l'ambiance",
      "QLC+API|setFunctionStatus|102|0" in o)
check("couches : ambiance restauree apres l'accent",
      o.count("QLC+API|setFunctionStatus|102|1") >= 2)
check("GM : ambiance applique son GM 120, restaure apres l'accent",
      "GM_VALUE|120" in o and o[-1] == "GM_VALUE|120")

# ---------------------------------------------------------------- test 2
# strobe : une anim demandee a 6 flashs/s ne produit que <= 4 flashs acceptes
client2 = FakeClient()
eng2 = MappingEngine(client2, "test_mapping_tmp.json", time_fn=clock)
clock.t = 10.0
eng2.on_event(10.0, "crash", 0.9, "on")
for _ in range(80):                 # 1,6 s de ticks de 20 ms
    clock.t += 0.02
    eng2.tick()
check("strobe : <= 4 flashs acceptes par seconde glissante",
      eng2.strobe.rate(11.2) <= 4)
eng2.strobe.reset()
eng2.strobe.allow(12.0)
check("strobe : deuxieme flash trop tot refuse", not eng2.strobe.allow(12.1))

# ---------------------------------------------------------------- test 3
# vitesse chaser au tempo : sidechain a 120 BPM -> message 500 ms
client3 = FakeClient()
eng3 = MappingEngine(client3, "test_mapping_tmp.json", time_fn=clock)
clock.t = 30.0
eng3.on_frame({"t": 30.0}, bpm=120.0)
eng3.on_event(30.0, "sidechain", 0.8, "on")
o3 = orders(client3)
check("speed : setFunctionSpeed 500 ms a 120 BPM",
      "QLC+API|setFunctionSpeed|112|500" in o3)
eng3.on_event(31.0, "sidechain", 0.2, "off")

# ---------------------------------------------------------------- test 4
# pulse : canal pousse puis repos via la rampe
client4 = FakeClient()
eng4 = MappingEngine(client4, "test_mapping_tmp.json", time_fn=clock)
clock.t = 40.0
eng4.on_event(40.0, "kick", 0.9, "on")
for _ in range(40):                 # 0,8 s de ticks : montee puis repos
    clock.t += 0.02
    eng4.tick()
o4 = orders(client4)
check("pulse : canal 41 pousse vers 255", any(m == "CH|41|255" for m in o4))
check("pulse : retour au repos 0", "CH|41|0" in o4)

# ---------------------------------------------------------------- test 5
# watchdog : plus d'audio -> repli calme ; retour audio -> remonte
client5 = FakeClient()
eng5 = MappingEngine(client5, "test_mapping_tmp.json", time_fn=clock)
clock.t = 60.0
eng5.on_frame({"t": 60.0}, bpm=100.0)
eng5.on_event(60.0, "pads", 1.0, "on")
clock.t = 64.0
eng5.tick()                       # 4 s sans frame -> fallback
o5 = orders(client5)
check("watchdog : repli calme (GM 40 + scene fallback)",
      "GM_VALUE|40" in o5 and "QLC+API|setFunctionStatus|101|1" in o5)
clock.t = 65.0
eng5.on_frame({"t": 65.0}, bpm=100.0)      # retour audio
o5b = orders(client5)
check("watchdog : retour a la normale (GM remonte)",
      o5b[-1] == "GM_VALUE|255")

# ---------------------------------------------------------------- test 8
# vitesse tempo : bpm*2 -> croche ; rafraichie si le BPM change en cours de hold
client8 = Qlc8 = None
client8 = FakeClient()
eng8 = MappingEngine(client8, "test_mapping_tmp.json", time_fn=clock)
clock.t = 90.0
eng8.on_frame({"t": 90.0}, bpm=120.0)
eng8.on_event(90.0, "energy_high", 1.0, "on")
o8 = orders(client8)
check("speed : bpm*2 a 120 BPM -> pas de 250 ms (croche)",
      "QLC+API|setFunctionSpeed|103|250" in o8)
clock.t = 92.0
eng8.on_frame({"t": 92.0}, bpm=104.0)      # le tempo change pendant le hold
o8 = orders(client8)
check("speed : rafraichi a 104 BPM -> 288 ms",
      "QLC+API|setFunctionSpeed|103|288" in o8)
eng8.on_frame({"t": 93.0}, bpm=104.0)     # BPM identique : pas de nouvel ordre
n_before = len(o8)
o8b = orders(client8)
check("speed : pas de doublon si le BPM ne change pas",
      len(o8b) == n_before)
eng8.on_event(94.0, "energy_high", 0.1, "off")

# ---------------------------------------------------------------- test 7
# fin de morceau : fonctions hold stoppees, GM blackout, canaux au repos
client7 = FakeClient()
eng7 = MappingEngine(client7, "test_mapping_tmp.json", time_fn=clock)
clock.t = 80.0
eng7.on_event(80.0, "pads", 1.0, "on")
eng7.on_event(80.5, "crash", 0.9, "on")
for _ in range(10):               # laisse partir un flash strobe
    clock.t += 0.02
    eng7.tick()
clock.t = 81.5
eng7.finish()
for _ in range(30):               # rampes redescendent
    clock.t += 0.02
    eng7.tick()
o7 = orders(client7)
ch21 = [m for _, m in client7.demo_log if m.startswith("CH|21|")]
check("fin : pads stoppe", "QLC+API|setFunctionStatus|102|0" in o7)
check("fin : blackout GM 0", "GM_VALUE|0" in o7)
check("fin : canal strobe redescend au repos 0",
      ch21 and ch21[-1] == "CH|21|0")

# ---------------------------------------------------------------- test 6
# panic : tout stoppe, GM 0
client6 = FakeClient()
eng6 = MappingEngine(client6, "test_mapping_tmp.json", time_fn=clock)
eng6.panic()
o6 = orders(client6)
check("panic : GM a 0", "GM_VALUE|0" in o6)
check("panic : fonctions stoppees",
      "QLC+API|setFunctionStatus|102|0" in o6)

os.remove("test_mapping_tmp.json")
print()
print("SUCCES" if ok else "ECHEC")
sys.exit(0 if ok else 1)
