"""M1 - Capture audio.

Deux modes :
- fichier (WAV stdlib ; FLAC si le module 'soundfile' est installe) ;
- peripherique loopback (si le module 'sounddevice' est installe),
  pour capter la sortie de Virtual DJ via un cable audio virtuel.

Renvoie des blocs d'echantillons mono (floats Python simples).
"""

import wave


class FileCapture:
    """Lecture d'un fichier WAV (stdlib) ou FLAC/OGG (via soundfile si dispo)."""

    def __init__(self, path, blocksize=512):
        self.blocksize = blocksize
        if path.lower().endswith(".wav"):
            self._wf = wave.open(path, "rb")
            self.sr = self._wf.getframerate()
            self.channels = self._wf.getnchannels()
            self._mode = "wave"
            self._sf = None
        else:
            try:
                import soundfile as sf   # dependance optionnelle (FLAC/OGG)
            except ImportError:
                raise SystemExit(
                    f"\nLe fichier '{path}' n'est pas un WAV : la lecture FLAC/OGG\n"
                    "necessite le module 'soundfile'.\n"
                    "Installez-le avec :   python3 -m pip install soundfile\n"
                    "(ou convertissez le fichier en WAV)\n")
            self._sf = sf.SoundFile(path)
            self.sr = self._sf.samplerate
            self.channels = self._sf.channels
            self._mode = "soundfile"
            self._wf = None

    def blocks(self):
        """Iterateur de blocs mono (mixage des canaux)."""
        while True:
            if self._mode == "wave":
                raw = self._wf.readframes(self.blocksize)
                if not raw:
                    return
                import struct
                w = self._wf.getsampwidth()
                fmt = {1: "b", 2: "h", 4: "i"}[w]
                data = struct.unpack("<" + fmt * (len(raw) // w), raw)
                if w == 1:
                    data = [(d - 128) / 128.0 for d in data]  # 8 bits non signe
                else:
                    scale = float(1 << (8 * w - 1))
                    data = [d / scale for d in data]
            else:
                # soundfile renvoie un tableau numpy (n_echantillons, canaux)
                arr = self._sf.read(self.blocksize, dtype="float64",
                                    always_2d=True)
                if arr.shape[0] == 0:
                    return
                # aplatir en liste plate Python : [s0c0, s0c1, s1c0, s1c1, ...]
                # (meme disposition que le chemin WAV, mixage ci-dessous partage)
                data = [float(v) for v in arr.reshape(-1)]
            # mixage mono (commun aux deux chemins)
            ch = self.channels
            mono = [sum(data[i * ch:(i + 1) * ch]) / ch
                    for i in range(len(data) // ch)]
            if mono:
                yield mono

    def close(self):
        if self._wf:
            self._wf.close()
        if self._sf:
            self._sf.close()


def find_device(devices, motif):
    """Cherche un peripherique dont le nom contient motif (insensible a la casse).

    'devices' : iterable de dicts avec 'name' (ex. sounddevice.query_devices()).
    Retourne le premier dict trouve, sinon None.
    """
    m = motif.lower()
    for d in devices:
        if m in str(d.get("name", "")).lower():
            return d
    return None


class DeviceCapture:
    """Capture d'un peripherique audio (loopback VB-Cable etc.), via sounddevice.

    Cote P4 : Virtual DJ route sa sortie vers 'CABLE Input' ; le module
    capte 'CABLE Output'. La frequence reelle du peripherique (souvent
    48000 Hz) est lue depuis ses parametres, pas imposee.
    """

    def __init__(self, device=None, samplerate=None, blocksize=512):
        import sounddevice as sd
        self._sd = sd
        all_dev = sd.query_devices()
        if device is None:
            # auto-detection du cable virtuel VB-CABLE
            found = find_device(all_dev, "CABLE Output")
            if found is None:
                names = "\n".join(f"  [{i}] {d['name']}"
                                  for i, d in enumerate(all_dev))
                raise SystemExit(
                    "\nPériphérique 'CABLE Output' introuvable.\n"
                    "Périphériques vus par sounddevice :\n" + names +
                    "\n\nRelancez avec --cable \"NOM exact\" ou "
                    "installez VB-CABLE.\n")
            device = found["name"]
        elif not str(device).isdigit() and find_device(all_dev, str(device)) is None:
            raise SystemExit(
                f"\nPériphérique '{device}' introuvable.\n"
                "Listez les entrées avec :  python3 main.py --devices\n")
        if isinstance(device, int) or str(device).isdigit():
            info = all_dev[int(device)]
        else:
            info = find_device(all_dev, str(device))
        self.device_name = info["name"]
        self.sr = int(samplerate or info.get("default_samplerate", 44100))
        self.channels = int(min(2, info.get("max_input_channels", 2) or 2))
        self.blocksize = blocksize
        self.stream = sd.InputStream(device=info["index"], channels=self.channels,
                                     samplerate=self.sr, blocksize=blocksize)

    def blocks(self):
        self.stream.start()
        try:
            while True:
                try:
                    data, _overflow = self.stream.read(self.blocksize)
                except Exception:
                    continue
                if data is None or len(data) == 0:
                    continue
                if self.channels == 1:
                    mono = [float(v) for v in data]
                else:
                    mono = [(float(f[0]) + float(f[1])) / 2.0 for f in data]
                if mono:
                    yield mono
        finally:
            self.stream.stop()

    def close(self):
        pass
