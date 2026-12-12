"""Tests M5 (P3) : limiteur strobe, rampes de position, watchdog."""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from safety import StrobeLimiter, PosRamp, Watchdog

ok = True
def check(name, cond):
    global ok
    print(("SUCCES " if cond else "ECHEC ") + name)
    ok = ok and cond

# --- StrobeLimiter : jamais plus de 4 flashs/s percus, intervalle >= 0,25 s
lim = StrobeLimiter()
t, accepted = 0.0, []
for i in range(40):                      # demande de flash tous les 50 ms pendant 2 s
    if lim.allow(t):
        accepted.append(t)
    t += 0.05
# fenetre glissante : max 4 par seconde
bad = 0
for a in accepted:
    if sum(1 for b in accepted if a <= b < a + 1.0) > 4:
        bad += 1
check("strobe : <= 4 flashs par seconde glissante", bad == 0)
check("strobe : intervalle minimal >= 0,25 s",
      all(b - a >= 0.249 for a, b in zip(accepted, accepted[1:])))
check("strobe : des demandes ont bien ete refusees", lim.refused > 0)

# cadence extreme : 100 flashs demandes en 0,5 s
lim2 = StrobeLimiter()
acc2 = sum(1 for i in range(100) if lim2.allow(i * 0.005))
check("strobe : rafale bloquee (<= 4 acceptes)", acc2 <= 4)

# --- PosRamp : progression par pas limites, atteinte de la cible
ramp = PosRamp(max_step=20)
ramp.set_target(1, 200)
moves = []
for _ in range(30):
    moves.extend(ramp.tick())
vals = [v for a, v in moves if a == 1]
check("ramp : pas limites a max_step", all(abs(v - (vals[i-1] if i else 0)) <= 20
                                           for i, v in enumerate(vals)))
check("ramp : cible 200 atteinte", vals and vals[-1] == 200)
check("ramp : arret des ecritures apres la cible", ramp.tick() == [])

# --- Watchdog
wd = Watchdog(timeout=3.0)
wd.feed(0.0)
check("watchdog : actif tant qu'on nourrit", not wd.expired(2.0))
check("watchdog : expire apres 3 s sans audio", wd.expired(3.5))
check("watchdog : retour signalne par feed", wd.feed(4.0))

print()
print("SUCCES" if ok else "ECHEC")
sys.exit(0 if ok else 1)
