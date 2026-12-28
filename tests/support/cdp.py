import base64
import json
import os
import socket
import struct
import subprocess
import time
import urllib.request

from .server import find_free_port


class CDPClient:
    """Minimal stdlib-only Chrome DevTools Protocol WebSocket client."""

    def __init__(self, chrome_bin: str, width: int = 1440, height: int = 900):
        self.chrome_bin = chrome_bin
        self.width = width
        self.height = height
        self.proc = None
        self.sock = None
        self._buf = b""
        self._next_id = 1
        self.exceptions = []

    def __enter__(self):
        self.debug_port = find_free_port()
        self.proc = subprocess.Popen(
            [
                self.chrome_bin,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                f"--window-size={self.width},{self.height}",
                f"--remote-debugging-port={self.debug_port}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        ws_url = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                data = json.loads(
                    urllib.request.urlopen(f"http://127.0.0.1:{self.debug_port}/json/list", timeout=1).read()
                )
                pages = [d for d in data if d.get("type") == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.08)
        if not ws_url:
            raise RuntimeError("Headless Chrome CDP endpoint failed to start")

        path = "/" + ws_url.split("/", 3)[3]
        self.sock = socket.create_connection(("127.0.0.1", self.debug_port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.debug_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            resp += chunk
        if b"101 " not in resp:
            raise RuntimeError(f"WebSocket handshake failed: {resp!r}")
        self._buf = resp.split(b"\r\n\r\n", 1)[1]
        self.call("Page.enable")
        self.call("Runtime.enable")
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

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("WebSocket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        cid = self._next_id
        self._next_id += 1
        self._send(json.dumps({"id": cid, "method": method, "params": params or {}}).encode())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hdr = self._recv_exact(2)
            n = hdr[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._recv_exact(8))[0]
            msg = json.loads(self._recv_exact(n).decode("utf-8", "replace"))
            if msg.get("method") == "Runtime.exceptionThrown":
                details = msg.get("params", {}).get("exceptionDetails", {})
                desc = details.get("exception", {}).get("description") or details.get("text", "Exception")
                self.exceptions.append(desc)
            if msg.get("id") == cid:
                return msg
        raise TimeoutError(f"CDP call timed out: {method}")

    def set_viewport(self, width: int, height: int):
        self.width = width
        self.height = height
        self.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
        )

    def eval_json(self, js: str, await_promise: bool = False):
        params = {"expression": f"JSON.stringify(({js}))"}
        if await_promise:
            params["awaitPromise"] = True
            params["expression"] = f"(async () => JSON.stringify(await ({js})))()"
        res = self.call("Runtime.evaluate", params)
        r = res.get("result", {}).get("result", {})
        if "value" not in r:
            raise AssertionError(f"JS eval failed: {res}")
        return json.loads(r["value"])

    def diagnostics(self) -> dict:
        try:
            return self.eval_json(
                """({
                    href: location.href,
                    readyState: document.readyState,
                    viewport: `${window.innerWidth}x${window.innerHeight}`,
                    bodyClass: document.body ? document.body.className : null,
                })"""
            )
        except Exception as exc:
            return {"diagnostic_error": str(exc)}

    def wait_until(self, predicate, description: str, timeout: float = 5.0, interval: float = 0.04):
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
        elapsed = time.monotonic() - start
        diag = self.diagnostics()
        raise AssertionError(
            f"Timed out after {elapsed:.2f}s waiting for {description}; "
            f"last_val={last_val!r}; last_err={last_err!r}; diag={diag}; exceptions={self.exceptions}"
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

    def navigate(self, url: str, wait_s: float | None = None, ready_js: str | None = None, timeout: float = 5.0):
        nav_token = f"{time.monotonic_ns()}"
        try:
            self.call("Runtime.evaluate", {"expression": f"window.__test_prev_nav = {json.dumps(nav_token)};"})
        except Exception:
            pass
        self.call("Page.navigate", {"url": url})
        extra = f" && Boolean(({ready_js}))" if ready_js else ""
        check_js = (
            f"window.__test_prev_nav !== {json.dumps(nav_token)} "
            f"&& document.readyState === 'complete' "
            f"&& Boolean(document.body){extra}"
        )
        self.wait_until(lambda: self.eval_json(check_js), f"navigate({url})", timeout=timeout)
        self.wait_layout_stable()
