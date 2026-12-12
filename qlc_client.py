"""M6 - Client WebSocket vers l'API Web de QLC+ 5 (Python pur, stdlib).

Implemente le protocole WebSocket (RFC 6455) sans dependance :
- handshake HTTP Upgrade vers ws://<hote>:9999/qlcplusWS
- trames clientes masquees (texte), lecture des trames serveur
- gestion ping/pong et fermeture

API QLC+ utilisee (cf. doc Web API v5) :
  QLC+API|getFunctionsList               -> liste plate id|nom|
  QLC+API|setFunctionStatus|<fID>|<0/1>  -> demarrer/arreter une fonction
  CH|<adresseAbsolue>|<0-255>            -> ecrire un canal DMX
  GM_VALUE|<0-255>                        -> Grand Master
  POLL                                    -> keep-alive

Le client maintient une file sortante avec coalescence : pour un meme canal,
seule la derniere valeur en attente est envoyee (limite le trafic).
Mode demo : sans QLC+, les ordres sont journalises.
"""

import base64
import hashlib
import json
import os
import socket
import struct
import threading
import time

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _ws_key():
    raw = os.urandom(16)
    return base64.b64encode(raw).decode()


def _build_frame(payload, opcode=0x1, mask=True):
    """Construit une trame WebSocket client (masquee)."""
    data = payload.encode() if isinstance(payload, str) else payload
    header = bytearray()
    header.append(0x80 | opcode)          # FIN + opcode (1=texte)
    n = len(data)
    mask_bit = 0x80 if mask else 0
    if n < 126:
        header.append(mask_bit | n)
    elif n < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack(">H", n))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack(">Q", n))
    if mask:
        key = os.urandom(4)
        header.extend(key)
        data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
    return bytes(header) + bytes(data)


class QlcClient:
    """Client API QLC+ avec file sortante, coalescence et reconnexion.

    Utilisation :
        c = QlcClient("127.0.0.1", 9999, demo=False)
        c.start()
        c.set_function("12", True)
        c.set_channel(421, 200)
        c.set_grand_master(255)
        c.request_functions_list()
        for msg in c.incoming(): ...
        c.stop()
    """

    def __init__(self, host="127.0.0.1", port=9999, demo=False,
                 min_interval=0.02, poll_interval=5.0, log=None):
        self.host, self.port = host, port
        self.demo = demo
        self.min_interval = min_interval      # cadence max d'envoi par canal
        self.poll_interval = poll_interval
        self.log = log or (lambda *a: None)

        self._sock = None
        self._rbuf = b""
        self._out_q = {}                       # coalescence : cle -> trame
        self._in_q = []
        self._lock = threading.Lock()
        self._last_sent = {}                   # cle -> t
        self._stop = threading.Event()
        self._connected = threading.Event()
        self.threads = []
        self.sent_count = 0
        self.demo_log = []                    # journal en mode demo
        self.functions = []                   # cache des fonctions

    # ---------------- cycle de vie ----------------------------------- #
    def start(self):
        t1 = threading.Thread(target=self._sender_loop, daemon=True)
        t2 = threading.Thread(target=self._reader_loop, daemon=True)
        self.threads = [t1, t2]
        for t in self.threads:
            t.start()

    def stop(self):
        self._stop.set()
        try:
            if self._sock:
                self._send_raw(_build_frame("", opcode=0x8))
                self._sock.close()
        except OSError:
            pass

    def wait_connected(self, timeout=3.0):
        return self._connected.wait(timeout)

    # ---------------- API QLC+ --------------------------------------- #
    def send(self, message):
        """Empote un message texte (coalescence par contenu exact)."""
        key = ("msg", message)
        with self._lock:
            self._out_q[key] = message

    def set_function(self, fid, on):
        self.send(f"QLC+API|setFunctionStatus|{fid}|{1 if on else 0}")

    def set_channel(self, addr, value):
        """Ecriture d'un canal absolu avec coalescence par canal."""
        v = max(0, min(255, int(value)))
        key = ("ch", addr)
        with self._lock:
            self._out_q[key] = f"CH|{addr}|{v}"

    def set_grand_master(self, value):
        self.send(f"GM_VALUE|{max(0, min(255, int(value)))}")

    def request_functions_list(self):
        self.send("QLC+API|getFunctionsList")

    def incoming(self):
        """Iterateur bloquant des messages recus du serveur."""
        while not self._stop.is_set():
            with self._lock:
                if self._in_q:
                    msg = self._in_q.pop(0)
                    yield msg
                    continue
            time.sleep(0.005)

    # ---------------- boucles internes -------------------------------- #
    def _connect(self):
        if self.demo:
            self._connected.set()
            return True
        try:
            s = socket.create_connection((self.host, self.port), timeout=3)
            key = _ws_key()
            req = (f"GET /qlcplusWS HTTP/1.1\r\n"
                   f"Host: {self.host}:{self.port}\r\n"
                   f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\n"
                   f"Sec-WebSocket-Version: 13\r\n\r\n")
            s.sendall(req.encode())
            # lire la reponse d'upgrade
            resp = b""
            while b"\r\n\r\n" not in resp:
                chunk = s.recv(4096)
                if not chunk:
                    raise OSError("reponse vide")
                resp += chunk
            head = resp.decode(errors="replace")
            if "101" not in head.split("\r\n")[0]:
                raise OSError(f"upgrade refuse : {head.splitlines()[0]}")
            expect = base64.b64encode(
                hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
            if expect not in head:
                raise OSError("Sec-WebSocket-Accept invalide")
            s.settimeout(1.0)
            self._sock = s
            self._connected.set()
            self.log("QLC+ : connexion etablie")
            return True
        except OSError as e:
            self.log(f"QLC+ : connexion echouee ({e}), nouvel essai plus tard")
            return False

    def _sender_loop(self):
        last_poll = 0.0
        while not self._stop.is_set():
            now = time.time()
            if not self._connected.is_set():
                if not self._connect():
                    time.sleep(2.0)
                    continue
            # keep-alive POLL
            if now - last_poll >= self.poll_interval and not self.demo:
                self.send("POLL")
                last_poll = now
            # flush de la file (respect de la cadence par canal)
            to_send = []
            with self._lock:
                for key in list(self._out_q.keys()):
                    t = self._last_sent.get(key, 0.0)
                    if now - t >= self.min_interval:
                        to_send.append((key, self._out_q.pop(key)))
                        self._last_sent[key] = now
            for key, msg in to_send:
                if self.demo:
                    self.demo_log.append((time.time(), msg))
                    self.log(f"[demo] -> {msg}")
                else:
                    try:
                        self.log(f"QLC+ -> {msg}")
                        self._send_raw(_build_frame(msg))
                    except OSError as e:
                        self.log(f"QLC+ : envoi echoue ({e}), deconnexion")
                        self._connected.clear()
                        break
                self.sent_count += 1
            time.sleep(0.004)

    def _send_raw(self, data):
        if self._sock:
            self._sock.sendall(data)

    def _reader_loop(self):
        while not self._stop.is_set():
            if self.demo or not self._connected.is_set():
                time.sleep(0.2)
                continue
            try:
                chunk = self._sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                self._connected.clear()
                continue
            if not chunk:
                self._connected.clear()
                continue
            self._rbuf += chunk
            self._drain_frames()

    def _drain_frames(self):
        """Extrait les trames serveur du tampon (non masquees)."""
        while True:
            frame, rest = self._parse_frame(self._rbuf)
            if frame is None:
                break
            self._rbuf = rest
            opcode, payload = frame
            if opcode == 0x1:  # texte
                text = payload.decode(errors="replace")
                self._handle_message(text)
            elif opcode == 0x9:  # ping -> pong
                try:
                    self._send_raw(_build_frame(payload, opcode=0xA))
                except OSError:
                    pass
            elif opcode == 0x8:  # close
                self._connected.clear()

    @staticmethod
    def _parse_frame(buf):
        if len(buf) < 2:
            return None, buf
        opcode = buf[0] & 0x0F
        masked = bool(buf[1] & 0x80)
        n = buf[1] & 0x7F
        pos = 2
        if n == 126:
            if len(buf) < 4:
                return None, buf
            n = struct.unpack(">H", buf[2:4])[0]
            pos = 4
        elif n == 127:
            if len(buf) < 10:
                return None, buf
            n = struct.unpack(">Q", buf[2:10])[0]
            pos = 10
        if masked:
            pos += 4
        if len(buf) < pos + n:
            return None, buf
        payload = bytearray(buf[pos:pos + n])
        if masked:
            mask = buf[pos - 4:pos]
            payload = bytearray(b ^ mask[i % 4] for i, b in enumerate(payload))
        return (opcode, bytes(payload)), buf[pos + n:]

    def _handle_message(self, text):
        # QLC+API|getFunctionsList|id|nom|id|nom|... (API v5, sans argument)
        if text.startswith("QLC+API|getFunctionsList"):
            parts = [p for p in text.split("|") if p != ""]
            # tolerate un ancien echo "|rq|"
            if len(parts) > 2 and parts[2] == "rq":
                parts = parts[:2] + parts[3:]
            pairs = []
            for i in range(2, len(parts) - 1, 2):
                pairs.append((parts[i], parts[i + 1]))
            self.functions = pairs
        with self._lock:
            self._in_q.append(text)
        self.log(f"QLC+ <- {text[:120]}")


# --------------------------------------------------------------------- #
class DemoMappingListener:
    """P2 : relie les evenements de signatures aux ordres QLC+.

    Table de mapping JSON (mapping.json), structure :
    {
      "kick":  {"function": "12", "mode": "trigger", "duration": 0.1},
      "pads":  {"function": "20", "mode": "hold"},
      ...
    }
    - mode "hold"    : la fonction demarre a l'activation, s'arrete au relachement
    - mode "trigger" : demarrage puis arret apres <duration> s
    - champ "gm" optionnel : valeur Grand Master pendant l'activation
    """

    def __init__(self, client, mapping_file="mapping.json"):
        self.client = client
        with open(mapping_file) as fh:
            data = json.load(fh)
        # format v2 (P3) : les regles sont dans "rules" ; sinon format plat P2
        self.mapping = data.get("rules", data) if isinstance(data, dict) else {}
        self._timers = {}

    def on_event(self, t, name, conf, state):
        rule = self.mapping.get(name)
        if not rule:
            return
        fid = rule.get("function")
        if not fid:
            return
        if state == "on":
            if rule.get("gm") is not None:
                self.client.set_grand_master(rule["gm"])
            self.client.set_function(fid, True)
            dur = rule.get("duration")
            if rule.get("mode", "trigger") == "trigger" and dur:
                self._timers[name] = (time.time() + dur, fid)
        else:  # off
            if rule.get("mode", "trigger") == "hold":
                self.client.set_function(fid, False)

    def tick(self):
        """A appeler periodiquement pour les arrets temporises."""
        now = time.time()
        for name in list(self._timers):
            due, fid = self._timers[name]
            if now >= due:
                self.client.set_function(fid, False)
                del self._timers[name]
