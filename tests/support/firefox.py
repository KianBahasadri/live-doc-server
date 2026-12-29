"""Stdlib-only headless Firefox WebDriver BiDi client (zero geckodriver/pip deps)."""

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time

from .server import find_free_port


def find_firefox() -> str | None:
    return shutil.which("firefox")


class FirefoxBiDiClient:
    def __init__(self, firefox_bin: str, width: int = 1440, height: int = 900):
        self.firefox_bin = firefox_bin
        self.width = width
        self.height = height
        self.proc = None
        self.sock = None
        self._profile_dir = None
        self._buf = b""
        self._next_id = 1
        self.context_id = None
        self.exceptions: list[str] = []
        self.console_errors: list[str] = []

    def __enter__(self):
        self.debug_port = find_free_port()
        self._profile_dir = tempfile.TemporaryDirectory(prefix="live-doc-ff-")
        env = dict(os.environ)
        env["MOZ_REMOTE_ALLOW_SYSTEM_ACCESS"] = "1"
        self.proc = subprocess.Popen(
            [
                self.firefox_bin,
                "--headless",
                "--no-remote",
                "--profile",
                self._profile_dir.name,
                f"--remote-debugging-port={self.debug_port}",
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            try:
                self.sock = socket.create_connection(("127.0.0.1", self.debug_port), timeout=20)
                break
            except OSError:
                time.sleep(0.1)
        if not self.sock:
            raise RuntimeError("Firefox WebDriver BiDi endpoint failed to start")

        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                "GET /session HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.debug_port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            resp += chunk
        if b"101 " not in resp:
            raise RuntimeError(f"Firefox BiDi WebSocket handshake failed: {resp!r}")
        self._buf = resp.split(b"\r\n\r\n", 1)[1]

        self.call("session.new", {"capabilities": {}})
        created = self.call("browsingContext.create", {"type": "tab"})
        self.context_id = created["result"]["context"]
        self.call("session.subscribe", {"events": ["log.entryAdded"]})
        self.set_viewport(self.width, self.height)
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self._profile_dir:
            self._profile_dir.cleanup()

    def _send(self, payload: bytes):
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + mask + masked)

    def _recv_frame(self) -> dict:
        while len(self._buf) < 2:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("Firefox BiDi socket closed")
            self._buf += chunk
        n = self._buf[1] & 0x7F
        off = 2
        if n == 126:
            while len(self._buf) < 4:
                self._buf += self.sock.recv(65536)
            n = struct.unpack("!H", self._buf[2:4])[0]
            off = 4
        elif n == 127:
            while len(self._buf) < 10:
                self._buf += self.sock.recv(65536)
            n = struct.unpack("!Q", self._buf[2:10])[0]
            off = 10
        while len(self._buf) < off + n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("Firefox BiDi socket closed")
            self._buf += chunk
        msg = json.loads(self._buf[off : off + n].decode("utf-8", "replace"))
        self._buf = self._buf[off + n :]
        return msg

    def _record_event(self, msg: dict):
        if msg.get("method") == "log.entryAdded":
            p = msg.get("params") or {}
            if p.get("type") == "javascript" and p.get("level") == "error":
                self.exceptions.append(p.get("text") or "JS error")
            elif p.get("level") == "error":
                self.console_errors.append(p.get("text") or "Console error")

    def call(self, method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
        cid = self._next_id
        self._next_id += 1
        self._send(json.dumps({"id": cid, "method": method, "params": params or {}}).encode())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = self._recv_frame()
            if msg.get("type") == "event":
                self._record_event(msg)
                continue
            if msg.get("id") == cid:
                if msg.get("type") == "error":
                    raise RuntimeError(f"BiDi {method} failed: {msg}")
                return msg
        raise TimeoutError(f"BiDi call timed out: {method}")

    def set_viewport(self, width: int, height: int):
        self.width = width
        self.height = height
        self.call(
            "browsingContext.setViewport",
            {"context": self.context_id, "viewport": {"width": width, "height": height}},
        )

    def eval_json(self, js: str, await_promise: bool = False):
        expr = f"(async () => JSON.stringify(await ({js})))()" if await_promise else f"JSON.stringify(({js}))"
        res = self.call(
            "script.evaluate",
            {
                "expression": expr,
                "target": {"context": self.context_id},
                "awaitPromise": await_promise,
            },
        )
        r = res.get("result") or {}
        if r.get("type") == "exception":
            raise AssertionError(f"Firefox JS eval exception: {r}")
        val = (r.get("result") or {}).get("value")
        if val is None:
            raise AssertionError(f"Firefox JS eval returned no value: {res}")
        return json.loads(val)

    def wait_until(self, predicate, description: str, timeout: float = 6.0, interval: float = 0.05):
        start = time.monotonic()
        deadline = start + timeout
        last_val = None
        last_err = None
        while time.monotonic() < deadline:
            try:
                val = predicate()
                last_val = val
                last_err = None
                if val:
                    return val
            except Exception as exc:
                last_err = exc
            time.sleep(interval)
        raise AssertionError(
            f"Firefox timed out after {time.monotonic() - start:.2f}s waiting for {description}; "
            f"last_val={last_val!r}; last_err={last_err!r}; exceptions={self.exceptions}"
        )

    def wait_layout_stable(self):
        self.eval_json(
            """(async () => {
                if (document.fonts && document.fonts.ready) await document.fonts.ready;
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                return true;
            })()""",
            await_promise=True,
        )
        has_shell = self.eval_json("Boolean(document.getElementById('__shell_root'))")
        if has_shell:
            self.wait_until(
                lambda: self.eval_json("Boolean(window.__ld && window.__ld.ready)"),
                "Firefox window.__ld.ready",
                timeout=8.0,
                interval=0.04,
            )
            self.eval_json(
                """(async () => {
                    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                    return true;
                })()""",
                await_promise=True,
            )

    def navigate(self, url: str, ready_js: str | None = None, timeout: float = 8.0):
        self.call(
            "browsingContext.navigate",
            {"context": self.context_id, "url": url, "wait": "complete"},
            timeout=timeout,
        )
        extra = f" && Boolean(({ready_js}))" if ready_js else ""
        self.wait_until(
            lambda: self.eval_json(f"document.readyState === 'complete' && Boolean(document.body){extra}"),
            f"Firefox navigate({url})",
            timeout=timeout,
        )
        self.wait_layout_stable()

    def screenshot_bytes(self) -> bytes:
        res = self.call("browsingContext.captureScreenshot", {"context": self.context_id})
        return base64.b64decode(res["result"]["data"])
