"""Test P0-P1 : genere une piste synthetique de 24 s et verifie les signatures.

Structure de la piste (44.1 kHz mono, 16 bits) :
  0-2 s   silence
  2-8 s   nappes (accords sustaines) + segment vocal 3.5-6.5 s
  8-22 s  section dance : kick 4/4 a 120 BPM, snare sur les contretemps,
          charley en croches, crash a 8.0 s
  22-24 s fill de batterie (roulement de snares) puis fin
"""

import math
import struct
import wave
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

SR = 44100
DUR = 24.0
N = int(SR * DUR)
buf = [0.0] * N


def add(start, samples, gain=1.0):
    i0 = int(start * SR)
    for i, s in enumerate(samples):
        j = i0 + i
        if j < N:
            buf[j] += s * gain


def kick(dur=0.25, f0=110.0, f1=45.0):
    out = []
    for i in range(int(dur * SR)):
        t = i / SR
        f = f1 + (f0 - f1) * math.exp(-t * 25)
        env = math.exp(-t * 14)
        out.append(math.sin(2 * math.pi * f * t) * env * 0.9)
    return out


def snare(dur=0.22):
    import random
    random.seed(7)
    out = []
    lp = 0.0
    for i in range(int(dur * SR)):
        t = i / SR
        env = math.exp(-t * 18)
        noise = random.uniform(-1, 1)
        lp = lp * 0.6 + noise * 0.4          # bruit filtrise grossier
        body = math.sin(2 * math.pi * 190 * t) * math.exp(-t * 30) * 0.5
        out.append((lp * 0.8 + body) * env * 0.8)
    return out


def hihat(dur=0.06):
    import random
    random.seed(3)
    out = []
    lp = 0.0
    for i in range(int(dur * SR)):
        t = i / SR
        env = math.exp(-t * 90)
        noise = random.uniform(-1, 1)
        lp = lp * 0.2 + noise * 0.8          # bruit tres sibilant
        out.append(lp * env * 0.35)
    return out


def crash(dur=1.5):
    import random
    random.seed(11)
    out = []
    for i in range(int(dur * SR)):
        t = i / SR
        env = math.exp(-t * 3)
        out.append(random.uniform(-1, 1) * env * 0.4)
    return out


def pad(freqs, dur):
    out = []
    for i in range(int(dur * SR)):
        t = i / SR
        s = 0.0
        for k, f in enumerate(freqs):
            s += math.sin(2 * math.pi * f * t + k) / len(freqs)
        env = min(1.0, t * 2.0) * min(1.0, (dur - t) * 2.0) * 0.35
        out.append(s * env)
    return out


def voix(dur=3.0):
    """Voix synthetique : fondamental ~220 Hz + formants (500, 1500 Hz)
    + vibrato, tous dans la bande mid_low des formantes."""
    out = []
    for i in range(int(dur * SR)):
        t = i / SR
        vib = 1 + 0.02 * math.sin(2 * math.pi * 5.5 * t)
        f0 = 220.0 * vib
        s = (math.sin(2 * math.pi * f0 * t) * 0.5
             + math.sin(2 * math.pi * 500 * vib * t) * 0.4
             + math.sin(2 * math.pi * 1500 * vib * t) * 0.25)
        env = min(1.0, t * 4.0) * min(1.0, (dur - t) * 4.0) * 0.5
        out.append(s * env)
    return out


# --- structure --------------------------------------------------------- #
# nappes 2-8 s (Am : A3 C4 E4 -> 220, 261.6, 329.6)
add(2.0, pad([220.0, 261.63, 329.63], 6.0))
# segment vocal 3.5-6.5 s par-dessus les nappes
add(3.5, voix(3.0), 0.8)
# section dance 8-22 s
bpm = 120.0
beat = 60.0 / bpm                     # 0.5 s
t = 8.0
while t < 22.0:
    add(t, kick())                    # kick sur chaque temps
    add(t + beat / 2, snare(), 0.9)   # snare sur les contretemps
    add(t + beat / 4, hihat(), 0.8)   # charley en double-croches
    t += beat
add(8.0, crash())                     # crash d'entree de section
# fill final 22-24 s : roulement de snares serres + crash
t = 22.0
while t < 23.6:
    add(t, snare(), 0.7)
    t += 0.08
add(23.0, crash(), 0.7)

# --- ecriture WAV ------------------------------------------------------ #
path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_piste.wav")
wf = wave.open(path, "wb")
wf.setnchannels(1)
wf.setsampwidth(2)
wf.setframerate(SR)
frames = bytearray()
for s in buf:
    v = max(-1.0, min(1.0, s))
    frames += struct.pack("<h", int(v * 32000))
wf.writeframes(bytes(frames))
wf.close()
print(f"piste synthetique ecrite : {path} ({DUR:.0f} s)")

# --- analyse ------------------------------------------------------------ #
from main import analyze  # noqa: E402

log, eng = analyze(path, verbose=False)
events = eng.events

def fired(name):
    return sorted([e for e in events if e[1] == name])

checks = []

# silence / pads
checks.append(("silence detectee au debut", bool(fired("silence"))))
checks.append(("pads detectes", bool(fired("pads"))))

# kicks reguliers entre 8 et 22 s
kicks = [e[0] for e in fired("kick") if 8.2 < e[0] < 21.8]
iv = [round(kicks[i + 1] - kicks[i], 2) for i in range(len(kicks) - 1)]
ok_kick = len(kicks) >= 15 and all(0.3 < x < 0.7 for x in iv)
checks.append((f"kicks reguliers ({len(kicks)} declenchements, intervalles {iv[:5]}...)", ok_kick))

# snares sur les contretemps
snares = [e[0] for e in fired("snare") if 8.2 < e[0] < 21.8]
ok_snare = len(snares) >= 12
checks.append((f"snares ({len(snares)} declenchements)", ok_snare))

# crash et fill
checks.append(("crash detecte vers 8 s", any(abs(e[0] - 8.0) < 1.0 for e in fired("crash"))))
checks.append(("fill detecte vers 22-24 s", any(e[0] > 21.5 for e in fired("fill"))))

# BPM final
last_bpm = log[-1]["bpm"]
checks.append((f"BPM estime ~120 (obtenu {last_bpm:.0f})", 100 <= last_bpm <= 140))

sc = fired("sidechain")

print("\n=== VERIFICATIONS ===")
all_ok = True
for label, ok in checks:
    print(("  [OK] " if ok else "  [!!] ") + label)
    all_ok = all_ok and ok
print(f"  (info) sidechain: {len(sc)} declenchements")
print("\nRESULTAT :", "SUCCES" if all_ok else "A AJUSTER")
