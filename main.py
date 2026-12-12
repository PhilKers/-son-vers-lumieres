"""Point d'entree P0-P2 : analyse un fichier et journalise features + signatures.

Si QLC+ est joignable (ou --demo), les evenements pilotent aussi les
fonctions QLC+ selon mapping.json.

Usage :
    python3 main.py piste.wav
    python3 main.py piste.wav --json out.json
    python3 main.py piste.wav --qlc 127.0.0.1        # pilotage QLC+ reel
    python3 main.py piste.wav --demo                 # pilotage simule (journal)

Le journal JSON contient (pour recalibrage hors ligne) :
rms, flux, onset, energies et flux par bande, BPM, plus les evenements.
"""

import argparse
import json
import sys
import time

from capture import FileCapture
from features import FeatureExtractor
from signatures import SignatureEngine


def analyze(path, verbose=True, client=None, listener=None,
             realtime=False, avance=0.0):
    cap = FileCapture(path)
    fx = FeatureExtractor(samplerate=cap.sr)
    eng = SignatureEngine()
    log = []
    fed = 0
    if verbose:
        mode = "temps reel" if realtime else "analyse au plus vite"
        print(f"# Analyse de {path}  ({cap.sr} Hz, {cap.channels} canaux) [{mode}]")
    t0_wall = None
    for block in cap.blocks():
        fx.feed(block)
        fed += len(block)
        while fx.ready():
            f = fx.process_frame()
            bpm = fx.estimate_bpm(prev=eng.ctx.bpm) if f["frame"] % 8 == 0 else 0
            fired = eng.process(f, bpm)
            if listener is not None:
                listener.on_frame(f, eng.ctx.bpm)
            for (t, name, conf, state) in fired:
                if verbose:
                    print(f"  [{t:7.2f} s] {name:16s} {state}  conf={conf:.2f}  bpm={bpm:.0f}")
                if listener is not None:
                    listener.on_event(t, name, conf, state)
            if listener is not None:
                listener.tick()
            if realtime:
                # cale l'analyse sur la duree reelle de la chanson :
                # la frame de temps f["t"] doit arriver a t0_wall + f["t"]
                if t0_wall is None:
                    t0_wall = time.time() - f["t"]
                cible = t0_wall + f["t"] - avance
                attente = cible - time.time()
                if attente > 0:
                    time.sleep(attente)
            rec = {
                "t": round(f["t"], 3),
                "rms": round(f["rms"], 5),
                "flux": round(f["flux"], 5),
                "onset": f["onset"],
                "bands": {k: round(v, 6) for k, v in f["bands"].items()},
                "bflux": {k: round(v, 4) for k, v in f["bflux"].items()},
                "bfn": {k: round(v, 3) for k, v in f["bfn"].items()},
                "bpm": round(eng.ctx.bpm, 1),
            }
            log.append(rec)
    if verbose:
        print(f"# {fed} echantillons, {fx.frame_index} frames analyseees")
    if listener is not None:
        listener.finish()
    cap.close()
    return log, eng


def live_loop(cap, verbose=True, listener=None, stop_after=None):
    """P4 : boucle temps reel sur une capture (DeviceCapture ou FileCapture).

    Analyse le flux au fil de l'eau, pilote QLC+ via listener, jusqu'a
    interruption (Ctrl+C) ou stop_after secondes (tests). Le watchdog du
    moteur de mapping gere seul les silences / pauses / fins de morceau.
    Retourne le nombre de frames analysees.
    """
    from features import FeatureExtractor
    from signatures import SignatureEngine
    fx = FeatureExtractor(samplerate=cap.sr)
    eng = SignatureEngine()
    if verbose:
        print(f"# Live : {getattr(cap, 'device_name', cap)}  "
              f"({cap.sr} Hz, {getattr(cap, 'channels', 1)} canaux)")
        print("# Ctrl+C pour arreter (extinction propre des lyres)")
    frames = 0
    t_last_status = 0.0
    try:
        for block in cap.blocks():
            fx.feed(block)
            while fx.ready():
                f = fx.process_frame()
                frames += 1
                bpm = fx.estimate_bpm(prev=eng.ctx.bpm) if f["frame"] % 8 == 0 else 0
                fired = eng.process(f, bpm)
                if listener is not None:
                    listener.on_frame(f, eng.ctx.bpm)
                for (t, name, conf, state) in fired:
                    if verbose:
                        print(f"  [{t:7.2f} s] {name:16s} {state}  "
                              f"conf={conf:.2f}  bpm={eng.ctx.bpm:.0f}")
                    if listener is not None:
                        listener.on_event(t, name, conf, state)
                if listener is not None:
                    listener.tick()
                # statut periodique
                if verbose and f["t"] - t_last_status >= 5.0:
                    t_last_status = f["t"]
                    print(f"  ... {f['t']:6.1f} s  bpm={eng.ctx.bpm:.0f}  "
                          f"ordres={getattr(listener, 'ordered', '?')}")
            if stop_after is not None and frames > 0 and \
                    f["t"] >= stop_after:
                break
    except KeyboardInterrupt:
        pass
    finally:
        if listener is not None:
            listener.finish()
    return frames


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("fichier", nargs="?")
    ap.add_argument("--json", dest="json_out")
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--qlc", metavar="HOTE", help="adresse QLC+ (interface web activee)")
    ap.add_argument("--demo", action="store_true", help="mode simule : journalise les ordres")
    ap.add_argument("--cable", nargs="?", const="", default=None,
                    metavar="NOM",
                    help="P4 : ecoute en continu d'un peripherique audio "
                         "(defaut : CABLE Output de VB-CABLE)")
    ap.add_argument("--devices", action="store_true",
                    help="liste les peripheriques audio et quitte")
    ap.add_argument("--mapping", default="mapping.json",
                    help="fichier de mapping signature -> QLC+ (defaut mapping.json)")
    ap.add_argument("--realtime", action="store_true",
                    help="cale l'analyse sur la duree reelle du morceau "
                         "(lecture synchro avec un lecteur audio)")
    ap.add_argument("--avance", type=float, default=0.0, metavar="SEC",
                    help="avance des lumieres en secondes (defaut 0)")
    ap.add_argument("--panic", action="store_true",
                    help="arret d'urgence : stoppe toutes les fonctions et coupe le GM")
    args = ap.parse_args()

    if args.devices:
        try:
            import sounddevice as sd
        except ImportError:
            print("sounddevice n'est pas installe :")
            print("  python3 -m pip install sounddevice")
            return 1
        for i, d in enumerate(sd.query_devices()):
            chans = d.get("max_input_channels", 0)
            if chans and chans > 0:
                print(f"[{i}] {d['name']}  ({d.get('default_samplerate')} Hz)")
        return 0

    if args.cable is not None:
        # ---------------- mode P4 : live ----------------
        from capture import DeviceCapture
        nom = args.cable or None          # vide -> auto-detection
        try:
            cap = DeviceCapture(device=nom)
        except SystemExit as e:
            print(e)
            return 1
        client = listener = None
        if args.qlc or args.demo:
            from qlc_client import QlcClient
            from mapping import MappingEngine
            host, port = args.qlc or "127.0.0.1", 9999
            if ":" in host:
                host, _, p = host.partition(":")
                port = int(p)
            client = QlcClient(host=host, port=port, demo=bool(args.demo),
                               log=lambda m: print(f"  {m}"))
            listener = MappingEngine(client, args.mapping)
            client.start()
            client.wait_connected(3.0)
            if not args.demo:
                client.request_functions_list()
                t0 = time.time()
                while not client.functions and time.time() - t0 < 3.0:
                    time.sleep(0.05)
                if client.functions:
                    print("# Fonctions QLC+ (ID -> nom) :")
                    for fid, nom_ in client.functions:
                        print(f"#   {fid:>4}  {nom_}")
        try:
            live_loop(cap, verbose=not args.summary, listener=listener)
        finally:
            cap.close()
            if client is not None:
                time.sleep(0.5)
                client.stop()
                if args.demo:
                    print(f"-- {client.sent_count} ordres QLC+ journalises")
        return 0

    if args.panic:
        from qlc_client import QlcClient
        from mapping import MappingEngine
        client = QlcClient(host=args.qlc or "127.0.0.1")
        eng = MappingEngine(client, args.mapping)
        client.start()
        client.wait_connected(3.0)
        eng.panic()
        time.sleep(0.5)
        client.stop()
        print("-- arret d'urgence envoye (GM a 0, toutes fonctions stoppees)")
        return 0

    client = listener = None
    if args.qlc or args.demo:
        from qlc_client import QlcClient
        from mapping import MappingEngine

        # tolere "127.0.0.1" ou "127.0.0.1:9999"
        host, port = args.qlc or "127.0.0.1", 9999
        if ":" in host:
            host, _, p = host.partition(":")
            port = int(p)

        def qlc_log(msg):
            print(f"  {msg}")

        client = QlcClient(host=host, port=port, demo=bool(args.demo),
                           log=qlc_log)
        listener = MappingEngine(client, args.mapping)
        client.start()
        client.wait_connected(3.0)
        if not args.demo:
            client.request_functions_list()
            t0 = time.time()
            while not client.functions and time.time() - t0 < 3.0:
                time.sleep(0.05)
            if client.functions:
                print("# Fonctions QLC+ (ID -> nom) :")
                for fid, nom in client.functions:
                    print(f"#   {fid:>4}  {nom}")
            else:
                print("# 0 fonction recue de QLC+ en 3 s.")
                print("#   -> verifiez qu'un projet .qxw est charge dans QLC+")
                print("#      et qu'il contient des fonctions (scenes, chasers).")

    if not args.fichier:
        print("precisez un fichier audio, ou utilisez --cable (mode live)")
        return 1
    t0 = time.time()
    log, eng = analyze(args.fichier, verbose=not args.summary,
                       client=client, listener=listener,
                       realtime=args.realtime, avance=args.avance)
    print(f"-- {time.time() - t0:.1f} s de calcul")

    if client is not None:
        time.sleep(0.5)
        client.stop()
        if args.demo:
            print(f"-- {client.sent_count} ordres QLC+ journalises (mode demo)")

    if args.json_out:
        with open(args.json_out, "w") as fh:
            json.dump({"features": log,
                       "events": [{"t": t, "signature": n, "conf": c}
                                  for (t, n, c) in eng.events]}, fh)
        print(f"-- journal ecrit : {args.json_out}")


if __name__ == "__main__":
    sys.exit(main())
