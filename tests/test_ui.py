"""Automated server and headless-browser UI regression tests for live-doc-server.

Stdlib-only (zero pip/npm dependencies). Runs against ./example on a free local port.
Usage:
    python3 -m unittest discover -s tests -v
"""

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_SCRIPT = REPO_ROOT / "live_server.py"
EXAMPLE_DIR = REPO_ROOT / "example"


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_chrome() -> str | None:
    for name in ("google-chrome", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


class CDPClient:
    """Minimal stdlib WebSocket client for Chrome DevTools Protocol."""

    def __init__(self, chrome_bin: str, width: int = 1440, height: int = 900):
        self.chrome_bin = chrome_bin
        self.debug_port = find_free_port()
        self.width = width
        self.height = height
        self.proc = None
        self.sock = None
        self._next_id = 1
        self.exceptions: list[str] = []

    def __enter__(self):
        self.proc = subprocess.Popen(
            [
                self.chrome_bin,
                "--headless=new",
                "--disable-gpu",
                f"--remote-debugging-port={self.debug_port}",
                f"--window-size={self.width},{self.height}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        tabs = None
        for _ in range(40):
            try:
                raw = urllib.request.urlopen(
                    f"http://127.0.0.1:{self.debug_port}/json", timeout=1
                ).read()
                tabs = json.loads(raw)
                if tabs:
                    break
            except Exception:
                time.sleep(0.15)
        if not tabs:
            raise RuntimeError("Headless Chromium did not open CDP port")

        u = urlparse(tabs[0]["webSocketDebuggerUrl"])
        self.sock = socket.create_connection((u.hostname, u.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                f"GET {u.path} HTTP/1.1\r\n"
                f"Host: {u.hostname}:{u.port}\r\n"
                f"Upgrade: websocket\r\n"
                f"Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                f"Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        resp = b""
        while b"\r\n\r\n" not in resp:
            resp += self.sock.recv(4096)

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
        hdr = bytearray([0x81])
        n = len(payload)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.extend([0x80 | 126, (n >> 8) & 255, n & 255])
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", n))
        hdr.extend(mask)
        hdr.extend(bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        self.sock.sendall(hdr)

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("CDP socket closed")
            buf += chunk
        return buf

    def call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        cid = self._next_id
        self._next_id += 1
        self._send(json.dumps({"id": cid, "method": method, "params": params or {}}).encode())
        deadline = time.time() + timeout
        while time.time() < deadline:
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
        self.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
        )

    def navigate(self, url: str, wait_s: float = 0.8):
        self.call("Page.navigate", {"url": url})
        time.sleep(wait_s)

    def eval_json(self, js: str):
        res = self.call("Runtime.evaluate", {"expression": f"JSON.stringify(({js}))"})
        r = res.get("result", {}).get("result", {})
        if "value" not in r:
            raise AssertionError(f"JS eval failed: {res}")
        return json.loads(r["value"])


class LiveServerTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = find_free_port()
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.server = subprocess.Popen(
            [sys.executable, str(SERVER_SCRIPT), str(EXAMPLE_DIR), "--port", str(cls.port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(40):
            try:
                urllib.request.urlopen(f"{cls.base_url}/", timeout=1)
                return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("live_server.py failed to start")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "server", None):
            cls.server.terminate()
            try:
                cls.server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.server.kill()


class TestLiveServerHTTP(LiveServerTestBase):
    def test_root_html_contains_core_ui(self):
        html = urllib.request.urlopen(f"{self.base_url}/", timeout=5).read().decode("utf-8")
        for token in (
            "__mat_dark_btn",
            "__page_breaks_controls",
            "__page_settings_btn",
            "__page_settings_panel",
            "__export_controls",
            "__wc_hud",
        ):
            self.assertIn(token, html)

    def test_pdf_viewer_rejects_bad_paths(self):
        for qs, expected in (
            ("src=https://example.com/evil.pdf", 400),
            ("src=/materials/../index.html", 404),
            ("src=/materials/nonexistent.pdf", 404),
        ):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{self.base_url}/__pdf_viewer?{qs}", timeout=5)
            self.assertEqual(ctx.exception.code, expected, qs)
            ctx.exception.close()

    def test_export_pdf_default_and_overrides(self):
        if not find_chrome():
            self.skipTest("Chromium not installed")
        raw = urllib.request.urlopen(f"{self.base_url}/__export.pdf", timeout=25).read()
        self.assertTrue(raw.startswith(b"%PDF-"))
        over = urllib.request.urlopen(
            f"{self.base_url}/__export.pdf?paper=a4&margin=0.6&size=11&line=1.35&font=georgia",
            timeout=25,
        ).read()
        self.assertTrue(over.startswith(b"%PDF-"))


class TestLiveServerUI(LiveServerTestBase):
    @classmethod
    def setUpClass(cls):
        cls.chrome_bin = find_chrome()
        if not cls.chrome_bin:
            raise unittest.SkipTest("Chromium not installed")
        super().setUpClass()

    def test_pages_off_on_off_roundtrip_and_word_count_bracket(self):
        with CDPClient(self.chrome_bin, 1440, 900) as cdp:
            cdp.navigate(f"{self.base_url}/?rev=clean")

            # 1. Initial Pages: Off
            off1 = cdp.eval_json(
                """(() => {
                    const dm = document.querySelector('body > main.document');
                    const brk = dm.querySelector('.__section_wc_bracket');
                    const badge = brk && brk.querySelector('.__section_wc_badge');
                    const dr = dm.getBoundingClientRect();
                    const bkr = brk && brk.getBoundingClientRect();
                    return {
                        pagesOn: document.body.classList.contains('__show_page_breaks'),
                        gearDisp: getComputedStyle(document.getElementById('__page_settings_btn')).display,
                        hasBrk: !!brk,
                        hasFraction: !!(badge && badge.querySelector('.__wc_num') && badge.querySelector('.__wc_den')),
                        brkH: bkr ? Math.round(bkr.height) : 0,
                        attachDiff: bkr ? Math.round(bkr.left - dr.right) : null,
                        hScroll: document.documentElement.scrollWidth > window.innerWidth,
                    };
                })()"""
            )
            self.assertFalse(off1["pagesOn"])
            self.assertEqual(off1["gearDisp"], "none")
            self.assertTrue(off1["hasBrk"])
            self.assertTrue(off1["hasFraction"])
            self.assertGreater(off1["brkH"], 20)
            self.assertLessEqual(abs(off1["attachDiff"]), 2)
            self.assertFalse(off1["hScroll"])

            # 2. Switch Pages: On and open Page Layout popover
            on = cdp.eval_json(
                """(() => {
                    document.getElementById('__page_breaks_btn').click();
                    document.getElementById('__page_settings_btn').click();
                    const pv = document.getElementById('__paged_view');
                    const sh = pv.querySelector('.__page_sheet');
                    const brk = pv.querySelector('.__section_wc_bracket');
                    const shr = sh && sh.getBoundingClientRect();
                    const bkr = brk && brk.getBoundingClientRect();
                    const wcr = document.getElementById('__wc_hud').getBoundingClientRect();
                    return {
                        pagesOn: document.body.classList.contains('__show_page_breaks'),
                        gearDisp: getComputedStyle(document.getElementById('__page_settings_btn')).display,
                        panelDisp: getComputedStyle(document.getElementById('__page_settings_panel')).display,
                        sheets: pv.querySelectorAll('.__page_sheet').length,
                        sheetW: sh ? Math.round(sh.offsetWidth) : 0,
                        hasBrk: !!brk,
                        attachDiff: (bkr && shr) ? Math.round(bkr.left - shr.right) : null,
                        wcOverlapsSheet: shr ? wcr.left < shr.right : false,
                        wcText: document.getElementById('__wc_hud').textContent.trim(),
                        hScroll: document.documentElement.scrollWidth > window.innerWidth,
                    };
                })()"""
            )
            self.assertTrue(on["pagesOn"])
            self.assertNotEqual(on["gearDisp"], "none")
            self.assertEqual(on["panelDisp"], "block")
            self.assertGreaterEqual(on["sheets"], 1)
            self.assertEqual(on["sheetW"], 816)
            self.assertTrue(on["hasBrk"])
            self.assertLessEqual(abs(on["attachDiff"]), 2)
            self.assertFalse(on["wcOverlapsSheet"])
            self.assertIn("Executive Summary:", on["wcText"])
            self.assertFalse(on["hScroll"])

            # 3. Switch back Pages: Off — bracket MUST remain visible & flush
            off2 = cdp.eval_json(
                """(() => {
                    document.getElementById('__page_breaks_btn').click();
                    const dm = document.querySelector('body > main.document');
                    const pv = document.getElementById('__paged_view');
                    const brk = dm.querySelector('.__section_wc_bracket');
                    const dr = dm.getBoundingClientRect();
                    const bkr = brk && brk.getBoundingClientRect();
                    return {
                        pagesOn: document.body.classList.contains('__show_page_breaks'),
                        pagedActive: document.body.classList.contains('__paged_active'),
                        pvSheets: pv.querySelectorAll('.__page_sheet').length,
                        gearDisp: getComputedStyle(document.getElementById('__page_settings_btn')).display,
                        panelDisp: getComputedStyle(document.getElementById('__page_settings_panel')).display,
                        docVis: getComputedStyle(dm).visibility,
                        hasBrk: !!brk,
                        brkVis: brk ? getComputedStyle(brk).visibility : null,
                        brkH: bkr ? Math.round(bkr.height) : 0,
                        attachDiff: bkr ? Math.round(bkr.left - dr.right) : null,
                        hScroll: document.documentElement.scrollWidth > window.innerWidth,
                    };
                })()"""
            )
            self.assertFalse(off2["pagesOn"])
            self.assertFalse(off2["pagedActive"])
            self.assertEqual(off2["pvSheets"], 0)
            self.assertEqual(off2["gearDisp"], "none")
            self.assertEqual(off2["panelDisp"], "none")
            self.assertEqual(off2["docVis"], "visible")
            self.assertTrue(off2["hasBrk"])
            self.assertEqual(off2["brkVis"], "visible")
            self.assertGreater(off2["brkH"], 20)
            self.assertLessEqual(abs(off2["attachDiff"]), 2)
            self.assertFalse(off2["hScroll"])
            self.assertEqual(cdp.exceptions, [], f"Uncaught JS exceptions: {cdp.exceptions}")

    def test_dark_mode_toggle_always_visible(self):
        with CDPClient(self.chrome_bin, 1440, 900) as cdp:
            cdp.navigate(f"{self.base_url}/?rev=clean")
            res = cdp.eval_json(
                """(() => {
                    const btn = document.getElementById('__mat_dark_btn');
                    const dispBefore = getComputedStyle(btn).display;
                    btn.click();
                    const darkOn = document.body.classList.contains('__mat_dark');
                    const darkBg = getComputedStyle(document.querySelector('body > main.document')).backgroundColor;
                    btn.click();
                    const darkOff = document.body.classList.contains('__mat_dark');
                    return { dispBefore, darkOn, darkBg, darkOff };
                })()"""
            )
            self.assertNotEqual(res["dispBefore"], "none")
            self.assertTrue(res["darkOn"])
            self.assertEqual(res["darkBg"], "rgb(20, 24, 33)")
            self.assertFalse(res["darkOff"])
            self.assertEqual(cdp.exceptions, [])

    def test_no_horizontal_overflow_or_badge_clipping_across_widths(self):
        with CDPClient(self.chrome_bin, 1440, 900) as cdp:
            for width in (1440, 1200, 1000):
                cdp.set_viewport(width, 900)
                cdp.navigate(f"{self.base_url}/?rev=clean", wait_s=0.6)
                for pages_on in (False, True):
                    for collapsed in (False, True):
                        r = cdp.eval_json(
                            f"""(() => {{
                                if ({str(pages_on).lower()} !== document.body.classList.contains('__show_page_breaks'))
                                    document.getElementById('__page_breaks_btn').click();
                                document.body.classList.toggle('__comments_collapsed', {str(collapsed).lower()});
                                window.dispatchEvent(new Event('resize'));
                                const root = {str(pages_on).lower()}
                                    ? document.getElementById('__paged_view')
                                    : document.querySelector('body > main.document');
                                const badge = root.querySelector('.__section_wc_badge');
                                const br = badge.getBoundingClientRect();
                                const rightBound = {str(collapsed).lower()}
                                    ? window.innerWidth
                                    : document.getElementById('__comments_sidebar').getBoundingClientRect().left;
                                return {{
                                    hScroll: document.documentElement.scrollWidth > window.innerWidth,
                                    clipped: br.right > rightBound + 2,
                                    badgeRight: Math.round(br.right),
                                    rightBound: Math.round(rightBound),
                                }};
                            }})()"""
                        )
                        ctx = f"width={width} pages_on={pages_on} collapsed={collapsed} -> {r}"
                        self.assertFalse(r["hScroll"], ctx)
                        self.assertFalse(r["clipped"], ctx)
            self.assertEqual(cdp.exceptions, [])


if __name__ == "__main__":
    unittest.main()
