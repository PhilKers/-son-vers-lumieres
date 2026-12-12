"""Mock d'un serveur QLC+ 5 (interface WebSocket) pour tester le client.

Implemente juste assez de RFC 6455 cote serveur :
- handshake Upgrade avec Sec-WebSocket-Accept valide
- lecture des trames clientes masquees, envoi de trames non masquees
- repond a QLC+API|getFunctionsList par une liste d'exemple
- journalise tout ce qu'il recoit
"""

import base64
import hashlib
import socket
import struct
import threading

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

FUNCTIONS = "QLC+API|getFunctionsList|101|Ambiance bleue|104|Pulse PAR|" \
            "105|Snare flash|107|Whiteout|109|Spot voix|12|Scene test"


def _parse_masked_frame(buf):
    """Lit une trame client (masquee) ; renvoie (opcode, payload, reste) ou None."""
    if len(buf) < 2:
        return None, b"", buf
    opcode = buf[0] & 0x0F
    n = buf[1] & 0x7F
    pos = 2
    if n == 126:
        if len(buf) < 4:
            return None, b"", buf
        n = struct.unpack(">H", buf[2:4])[0]
        pos = 4
    elif n == 127:
        if len(buf) < 10:
            return None, b"", buf
        n = struct.unpack(">Q", buf[2:10])[0]
        pos = 10
    if len(buf) < pos + 4 + n:
        return None, b"", buf
    mask = buf[pos:pos + 4]
    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(buf[pos + 4:pos + 4 + n]))
    return opcode, payload, buf[pos + 4 + n:]


def _server_frame(payload, opcode=0x1):
    data = payload.encode()
    header = bytearray()
    header.append(0x80 | opcode)
    n = len(data)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack(">H", n))
    else:
        header.append(127)
        header.extend(struct.pack(">Q", n))
    return bytes(header) + data


class MockQlcServer(threading.Thread):
    def __init__(self, port=9999):
        super().__init__(daemon=True)
        self.port = port
        self.received = []          # messages textes recus
        self.sock = None
        self.stop_flag = threading.Event()

    def run(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", self.port))
        srv.listen(1)
        srv.settimeout(1.0)
        while not self.stop_flag.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            self._serve(conn)
            break
        srv.close()

    def _serve(self, conn):
        conn.settimeout(2.0)
        # --- handshake ---
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk:
                return
            data += chunk
        head = data.decode(errors="replace")
        key = ""
        for line in head.split("\r\n"):
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
        accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        resp = ("HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n")
        conn.sendall(resp.encode())
        # --- boucle de lecture (les ordres du client) ---
        buf = b""
        while not self.stop_flag.is_set():
            try:
                chunk = conn.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while True:
                opcode, payload, rest = _parse_masked_frame(buf)
                if opcode is None:
                    buf = rest if rest else buf
                    break
                buf = rest
                if opcode == 0x8:
                    return
                if opcode in (0x9,):  # ping -> pong
                    conn.sendall(_server_frame(payload, opcode=0xA))
                    continue
                text = payload.decode(errors="replace")
                self.received.append(text)
                if text.startswith("QLC+API|getFunctionsList"):
                    conn.sendall(_server_frame(FUNCTIONS))
        conn.close()
