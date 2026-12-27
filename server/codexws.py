"""Minimal client for the Codex app-server daemon: WebSocket over its Unix control socket, JSON-RPC 2.0 on top.
Stdlib only. The daemon's socket path comes from `codex app-server daemon version` (socketPath)."""
import base64
import json
import os
import select
import socket
import struct
import subprocess
import threading
import time


def daemon_socket():
    """Where the daemon listens. On a busy Mac the command that tells can fail or say nothing; the usual place still works."""
    usual = os.path.join(os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex"),
                         "app-server-control", "app-server-control.sock")
    try:
        done = subprocess.run(["codex", "app-server", "daemon", "version"], capture_output=True, text=True, timeout=20)
        info = json.loads(done.stdout)
    except (subprocess.TimeoutExpired, ValueError) as error:
        if os.path.exists(usual):
            return usual
        reason = "it took over 20 s" if isinstance(error, subprocess.TimeoutExpired) else \
            (done.stderr.strip().splitlines() or ["no answer"])[-1][:200]
        raise RuntimeError(f"'codex app-server daemon version' failed: {reason}") from None
    if info.get("status") != "running":
        raise RuntimeError(f"the Codex app-server daemon isn't running ({info.get('status')})")
    return info["socketPath"]


class WS:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.wlock = threading.Lock()
        try:
            self.s.settimeout(5)
            self._upgrade(path)
            self.s.settimeout(None)
        except BaseException:
            self.close()
            raise

    def _upgrade(self, path):
        self.s.connect(path)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        deadline = time.monotonic() + 5
        while b"\r\n\r\n" not in head:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Codex WebSocket handshake")
            self.s.settimeout(remaining)
            chunk = self.s.recv(4096)
            if not chunk or len(head) > 65536:
                raise ConnectionError("incomplete WebSocket handshake")
            head += chunk
        head, self.buf = head.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError(head[:200].decode(errors="replace"))

    def _recv(self, n):
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("socket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send_text(self, text):
        data = text.encode()
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack(">Q", n)
        mask = os.urandom(4)
        hdr += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self._write(bytes(hdr) + masked)

    def _send_ctrl(self, op, payload=b""):
        mask = os.urandom(4)
        self._write(bytes([0x80 | op, 0x80 | len(payload)]) + mask +
                    bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _write(self, frame):
        deadline = time.monotonic() + 5
        if not self.wlock.acquire(timeout=5):
            raise TimeoutError("Codex WebSocket write lock")
        try:
            data = memoryview(frame)
            while data:
                timeout = max(0, deadline - time.monotonic())
                if not timeout or not select.select([], [self.s], [], timeout)[1]:
                    raise TimeoutError("Codex WebSocket write")
                try:
                    n = self.s.send(data, socket.MSG_DONTWAIT)
                except BlockingIOError:
                    continue
                if not n:
                    raise ConnectionError("Codex WebSocket closed")
                data = data[n:]
        finally:
            self.wlock.release()

    def recv_text(self):
        parts = []
        while True:
            b1, b2 = self._recv(2)
            fin, op = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv(8))[0]
            if b2 & 0x80:
                mask = self._recv(4)
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(self._recv(n)))
            else:
                payload = self._recv(n)
            if op == 0x9:
                self._send_ctrl(0xA, payload)
                continue
            if op == 0xA:
                continue
            if op == 0x8:
                raise ConnectionError("closed by server")
            parts.append(payload)
            if fin:
                return b"".join(parts).decode(errors="replace")

    def close(self):
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        finally:
            self.s.close()


NO_REPLY = object()   # on_request may return this: the request was resolved elsewhere, send nothing


class RPCError(RuntimeError):
    """The daemon explicitly rejected a JSON-RPC call."""


class Client:
    """JSON-RPC over WS. on_notify(method, params) is called from the reader thread; on_request(id, method,
    params) -> result (or raise, or NO_REPLY) runs in its own thread per request."""

    def __init__(self, on_notify=None, on_request=None, name="sess", on_disconnect=None):
        self.ws = WS(daemon_socket())
        self.on_notify = on_notify or (lambda m, p: None)
        self.on_request = on_request
        self.on_disconnect = on_disconnect or (lambda: None)
        self._id = 0
        self._pending = {}
        self._lock = threading.Lock()
        self.alive = True
        try:
            threading.Thread(target=self._reader, daemon=True).start()
            self.init = self.request("initialize", {
                "clientInfo": {"name": name, "version": "0.1"},
                "capabilities": {"experimentalApi": True},
            }, timeout=8)
            self.notify("initialized")
        except BaseException:
            self.close()
            raise

    def _send(self, msg):
        if not self.alive:
            raise ConnectionError("Codex connection lost")
        try:
            self.ws.send_text(json.dumps(msg))
        except OSError:
            self.close()
            raise

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def request(self, method, params, timeout=60):
        with self._lock:
            if not self.alive:
                raise ConnectionError("Codex connection lost")
            self._id += 1
            rid = self._id
            ev = threading.Event()
            slot = self._pending[rid] = [ev, None]
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            if not ev.wait(timeout):
                raise TimeoutError(method)
            msg = slot[1]
        finally:
            with self._lock:
                self._pending.pop(rid, None)
        if msg is None:
            raise ConnectionError("Codex connection lost")
        if "error" in msg:
            raise RPCError(f"{method}: {msg['error'].get('message') if isinstance(msg['error'], dict) else msg['error']}")
        return msg.get("result")

    def respond(self, rid, result=None, error=None):
        msg = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        self._send(msg)

    def _reader(self):
        try:
            while True:
                msg = json.loads(self.ws.recv_text())
                if "id" in msg and ("result" in msg or "error" in msg):
                    with self._lock:
                        slot = self._pending.get(msg["id"])
                        if slot:
                            slot[1] = msg
                            slot[0].set()
                elif "id" in msg and "method" in msg:
                    if self.on_request:
                        threading.Thread(target=self._serve, args=(msg,), daemon=True).start()
                    else:
                        self.respond(msg["id"], error={"code": -32601, "message": "not handled"})
                elif "method" in msg:
                    try:
                        self.on_notify(msg["method"], msg.get("params") or {})
                    except Exception:
                        pass
        except Exception:
            self.close()

    def _serve(self, msg):
        try:
            result = self.on_request(msg["id"], msg["method"], msg.get("params") or {})
            if result is not NO_REPLY:
                self.respond(msg["id"], result)
        except Exception as e:
            try:
                self.respond(msg["id"], error={"code": -32000, "message": str(e)})
            except Exception:
                pass

    def close(self):
        with self._lock:
            if not self.alive:
                return
            self.alive = False
            for ev, _ in self._pending.values():
                ev.set()
        try:
            self.ws.close()
        finally:
            self.on_disconnect()
