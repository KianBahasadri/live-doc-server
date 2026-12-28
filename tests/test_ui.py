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
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from support.cdp import CDPClient
from support.server import EXAMPLE_DIR, SERVER_SCRIPT, find_chrome, find_free_port


class LiveServerTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = find_free_port()
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls._stderr_file = tempfile.TemporaryFile(mode="w+b")
        cls.server = subprocess.Popen(
            [sys.executable, str(SERVER_SCRIPT), str(EXAMPLE_DIR), "--port", str(cls.port)],
            stdout=subprocess.DEVNULL,
            stderr=cls._stderr_file,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen(f"{cls.base_url}/", timeout=1)
                return
            except Exception:
                time.sleep(0.05)
        raise RuntimeError("live_server.py failed to start")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "server", None):
            cls.server.terminate()
            try:
                cls.server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.server.kill()
        if getattr(cls, "_stderr_file", None):
            cls._stderr_file.close()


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

    def test_pdf_viewer_theme_flip_button(self):
        if not find_chrome():
            self.skipTest("Chromium not installed")
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "proj"
            (d / "materials").mkdir(parents=True)
            (d / "index.html").write_text("<html><body><main>Doc</main></body></html>", encoding="utf-8")
            (d / "materials" / "sample.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
            port = find_free_port()
            url = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, str(SERVER_SCRIPT), str(d), "--port", str(port)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(40):
                    try:
                        urllib.request.urlopen(f"{url}/", timeout=1)
                        break
                    except Exception:
                        time.sleep(0.1)
                with CDPClient(find_chrome(), 1000, 700) as cdp:
                    cdp.call(
                        "Emulation.setEmulatedMedia",
                        {"features": [{"name": "prefers-color-scheme", "value": "dark"}]},
                    )
                    cdp.navigate(f"{url}/__pdf_viewer?src=/materials/sample.pdf", wait_s=0.6)
                    res = cdp.eval_json(
                        """(() => {
                            const btn = document.getElementById('theme_flip_btn');
                            const raw = document.getElementById('raw_link');
                            const initialDark = document.body.classList.contains('dark');
                            const labelBefore = btn.textContent.trim();
                            btn.click();
                            const afterClickDark = document.body.classList.contains('dark');
                            const pressed = btn.getAttribute('aria-pressed');
                            // Simulate site switching to light -> inverted PDF should flip to dark
                            window.dispatchEvent(new MessageEvent('message', { origin: location.origin, data: { type: 'live-mat-dark', dark: false } }));
                            const afterSiteLightDark = document.body.classList.contains('dark');
                            // Click again to stop inverting -> matches site (light)
                            btn.click();
                            const resetDark = document.body.classList.contains('dark');
                            return {
                                nextToRaw: btn.nextElementSibling === raw,
                                initialDark,
                                labelBefore,
                                afterClickDark,
                                pressed,
                                afterSiteLightDark,
                                resetDark,
                            };
                        })()"""
                    )
                    self.assertTrue(res["nextToRaw"])
                    self.assertTrue(res["initialDark"])
                    self.assertEqual(res["labelBefore"], "Light")
                    self.assertFalse(res["afterClickDark"])
                    self.assertEqual(res["pressed"], "true")
                    self.assertTrue(res["afterSiteLightDark"])
                    self.assertFalse(res["resetDark"])
                    self.assertEqual(cdp.exceptions, [])
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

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
                    const iconHref = () => {
                        const u = btn.querySelector('use');
                        return u ? u.getAttribute('href') : '';
                    };
                    const dispBefore = getComputedStyle(btn).display;
                    const bgInitial = getComputedStyle(btn).backgroundColor;
                    const initialMode = document.documentElement.dataset.themeMode;
                    const initialIcon = iconHref();

                    // device -> light
                    btn.click();
                    const lightMode = document.documentElement.dataset.themeMode;
                    const lightTheme = document.documentElement.dataset.theme;
                    const lightIcon = iconHref();
                    const lightDarkClass = document.body.classList.contains('__mat_dark');

                    // light -> dark
                    btn.click();
                    const darkMode = document.documentElement.dataset.themeMode;
                    const darkTheme = document.documentElement.dataset.theme;
                    const darkIcon = iconHref();
                    const darkOn = document.body.classList.contains('__mat_dark');
                    const darkBg = getComputedStyle(document.querySelector('body > main.document')).backgroundColor;
                    const bgDark = getComputedStyle(btn).backgroundColor;

                    // dark -> device
                    btn.click();
                    const backMode = document.documentElement.dataset.themeMode;
                    const backIcon = iconHref();
                    const storedBack = localStorage.getItem('live_mat_dark');

                    return {
                        dispBefore, bgInitial, initialMode, initialIcon,
                        lightMode, lightTheme, lightIcon, lightDarkClass,
                        darkMode, darkTheme, darkIcon, darkOn, darkBg, bgDark,
                        backMode, backIcon, storedBack,
                    };
                })()"""
            )
            self.assertNotEqual(res["dispBefore"], "none")
            self.assertEqual(res["bgInitial"], "rgba(0, 0, 0, 0)")
            self.assertEqual(res["bgDark"], "rgba(0, 0, 0, 0)")
            self.assertEqual(res["initialMode"], "device")
            self.assertEqual(res["initialIcon"], "#__lucide-monitor")
            self.assertEqual(res["lightMode"], "light")
            self.assertEqual(res["lightTheme"], "light")
            self.assertEqual(res["lightIcon"], "#__lucide-sun")
            self.assertFalse(res["lightDarkClass"])
            self.assertEqual(res["darkMode"], "dark")
            self.assertEqual(res["darkTheme"], "dark")
            self.assertEqual(res["darkIcon"], "#__lucide-moon")
            self.assertTrue(res["darkOn"])
            self.assertEqual(res["darkBg"], "rgb(17, 23, 27)")
            self.assertEqual(res["backMode"], "device")
            self.assertEqual(res["backIcon"], "#__lucide-monitor")
            self.assertEqual(res["storedBack"], "device")
            self.assertEqual(cdp.exceptions, [])

    def test_follows_system_theme_until_overridden(self):
        with CDPClient(self.chrome_bin, 1440, 900) as cdp:
            cdp.call(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": "prefers-color-scheme", "value": "dark"}]},
            )
            cdp.navigate(f"{self.base_url}/?rev=clean")
            initial = cdp.eval_json(
                """(() => {
                    localStorage.removeItem('live_mat_dark');
                    return {
                        mode: document.documentElement.dataset.themeMode,
                        theme: document.documentElement.dataset.theme,
                        darkClass: document.body.classList.contains('__mat_dark'),
                        darkBg: getComputedStyle(document.querySelector('body > main.document')).backgroundColor,
                    };
                })()"""
            )
            self.assertEqual(initial["mode"], "device")
            self.assertEqual(initial["theme"], "dark")
            self.assertTrue(initial["darkClass"])
            self.assertEqual(initial["darkBg"], "rgb(17, 23, 27)")

            # Switch system preference to light while in device mode
            cdp.call(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": "prefers-color-scheme", "value": "light"}]},
            )
            time.sleep(0.2)
            switched = cdp.eval_json(
                """(() => ({
                    mode: document.documentElement.dataset.themeMode,
                    theme: document.documentElement.dataset.theme,
                    darkClass: document.body.classList.contains('__mat_dark'),
                }))()"""
            )
            self.assertEqual(switched["mode"], "device")
            self.assertEqual(switched["theme"], "light")
            self.assertFalse(switched["darkClass"])

            # Click once (device -> light): manual light sticks when system flips to dark
            cdp.eval_json("(() => { document.getElementById('__mat_dark_btn').click(); return true; })()")
            cdp.call(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": "prefers-color-scheme", "value": "dark"}]},
            )
            time.sleep(0.2)
            overridden = cdp.eval_json(
                """(() => ({
                    stored: localStorage.getItem('live_mat_dark'),
                    mode: document.documentElement.dataset.themeMode,
                    theme: document.documentElement.dataset.theme,
                    darkClass: document.body.classList.contains('__mat_dark'),
                }))()"""
            )
            self.assertEqual(overridden["stored"], "light")
            self.assertEqual(overridden["mode"], "light")
            self.assertEqual(overridden["theme"], "light")
            self.assertFalse(overridden["darkClass"])

            # Cycle light -> dark -> device: device follows system (dark) again and tracks light
            cdp.eval_json("(() => { const b = document.getElementById('__mat_dark_btn'); b.click(); b.click(); return true; })()")
            back_dark = cdp.eval_json(
                """(() => ({
                    stored: localStorage.getItem('live_mat_dark'),
                    mode: document.documentElement.dataset.themeMode,
                    theme: document.documentElement.dataset.theme,
                    darkClass: document.body.classList.contains('__mat_dark'),
                }))()"""
            )
            self.assertEqual(back_dark["stored"], "device")
            self.assertEqual(back_dark["mode"], "device")
            self.assertEqual(back_dark["theme"], "dark")
            self.assertTrue(back_dark["darkClass"])

            cdp.call(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": "prefers-color-scheme", "value": "light"}]},
            )
            time.sleep(0.2)
            back_light = cdp.eval_json(
                """(() => ({
                    mode: document.documentElement.dataset.themeMode,
                    theme: document.documentElement.dataset.theme,
                    darkClass: document.body.classList.contains('__mat_dark'),
                }))()"""
            )
            self.assertEqual(back_light["mode"], "device")
            self.assertEqual(back_light["theme"], "light")
            self.assertFalse(back_light["darkClass"])
            self.assertEqual(cdp.exceptions, [])

    def test_spotlight_and_shortcuts_dialog(self):
        with CDPClient(self.chrome_bin, 1440, 900) as cdp:
            cdp.navigate(f"{self.base_url}/?rev=clean")
            res = cdp.eval_json(
                """(() => {
                    const trigger = document.getElementById('__spotlight_trigger');
                    const dlg = document.getElementById('__spotlight_dialog');
                    const input = document.getElementById('__spotlight_input');
                    const list = document.getElementById('__spotlight_results');
                    trigger.click();
                    const openCmd = dlg.open;
                    const cmdLabels = Array.from(list.querySelectorAll('.__dg_spotlight_label')).map((el) => el.textContent.trim());
                    // Switch to destination mode via Jump to...
                    list.querySelector('[data-idx="0"]').click();
                    const destModeLabel = input.getAttribute('aria-label');
                    const destCount = list.querySelectorAll('.__dg_spotlight_option').length;
                    dlg.close();
                    // Open keyboard shortcuts dialog via Alt+/
                    document.dispatchEvent(new KeyboardEvent('keydown', { key: '/', altKey: true, bubbles: true }));
                    const scDlg = document.getElementById('__shortcuts_dialog');
                    const scOpen = scDlg.open;
                    const scRows = scDlg.querySelectorAll('.__dg_shortcut_row').length;
                    scDlg.close();
                    return {
                        triggerW: Math.round(trigger.getBoundingClientRect().width),
                        triggerH: Math.round(trigger.getBoundingClientRect().height),
                        triggerText: trigger.textContent.trim(),
                        openCmd,
                        cmdLabels,
                        destModeLabel,
                        destCount,
                        scOpen,
                        scRows,
                    };
                })()"""
            )
            self.assertEqual(res["triggerW"], 72)
            self.assertEqual(res["triggerH"], 36)
            self.assertEqual(res["triggerText"], "")
            self.assertTrue(res["openCmd"])
            for expected in ("Jump to...", "Export as Markdown", "Export as PDF", "Cycle theme (Light / Dark / Device)", "Keyboard shortcuts"):
                self.assertIn(expected, res["cmdLabels"])
            self.assertEqual(res["destModeLabel"], "Jump to a destination")
            self.assertGreaterEqual(res["destCount"], 1)
            self.assertTrue(res["scOpen"])
            self.assertGreaterEqual(res["scRows"], 5)
            self.assertEqual(cdp.exceptions, [])

    def test_design_guide_geometry_and_comboboxes(self):
        with CDPClient(self.chrome_bin, 1440, 900) as cdp:
            cdp.navigate(f"{self.base_url}/?rev=clean")
            res = cdp.eval_json(
                """(() => {
                    document.getElementById('__page_breaks_btn').click();
                    document.getElementById('__page_settings_btn').click();
                    const panel = document.getElementById('__page_settings_panel');
                    const nativeSelects = panel.querySelectorAll('select').length;
                    const combos = panel.querySelectorAll('[role="combobox"]').length;
                    const paperInput = document.getElementById('__ps_paper_input');
                    paperInput.focus();
                    paperInput.click();
                    const paperMenu = document.getElementById('__ps_paper_list');
                    const a4Opt = Array.from(paperMenu.querySelectorAll('[role="option"]')).find((o) => o.dataset.value === 'a4');
                    if (!a4Opt) throw new Error('a4 option missing: open=' + paperMenu.classList.contains('open') + ' html=' + paperMenu.innerHTML);
                    a4Opt.click();
                    const sheetW = Math.round(document.querySelector('#__paged_view .__page_sheet').offsetWidth);
                    // Slider update
                    const marginSlider = document.getElementById('__ps_margin');
                    marginSlider.value = '0.8';
                    marginSlider.dispatchEvent(new Event('input', { bubbles: true }));
                    const marginOut = document.getElementById('__ps_margin_val').textContent.trim();
                    const rangeProg = marginSlider.style.getPropertyValue('--range-progress').trim();
                    // Check danger button radius (0px)
                    const delBtn = document.querySelector('#__comments_list button[data-action="delete"]');
                    const delRadius = delBtn ? getComputedStyle(delBtn).borderRadius : null;
                    return { nativeSelects, combos, sheetW, marginOut, rangeProg, delRadius };
                })()"""
            )
            self.assertEqual(res["nativeSelects"], 0)
            self.assertEqual(res["combos"], 2)
            self.assertEqual(res["sheetW"], 794)
            self.assertEqual(res["marginOut"], "0.80 in")
            self.assertNotEqual(res["rangeProg"], "")
            if res["delRadius"] is not None:
                self.assertEqual(res["delRadius"], "0px")
            self.assertEqual(cdp.exceptions, [])

    def test_comment_delete_dialog_and_toast(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td) / "sample"
            shutil.copytree(EXAMPLE_DIR, tmp_dir)
            port = find_free_port()
            url = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, str(SERVER_SCRIPT), str(tmp_dir), "--port", str(port)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(40):
                    try:
                        urllib.request.urlopen(f"{url}/", timeout=1)
                        break
                    except Exception:
                        time.sleep(0.1)
                with CDPClient(self.chrome_bin, 1440, 900) as cdp:
                    cdp.navigate(f"{url}/?rev=clean")
                    # Ensure at least one comment exists via API
                    has_open = cdp.eval_json("document.querySelectorAll('#__comments_list button[data-action=\"delete\"]').length")
                    if has_open == 0:
                        cdp.eval_json(
                            """fetch('/__comments', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json'},
                                body: JSON.stringify({author: 'Tester', quote: 'Executive Summary', content: 'Check'})
                            }).then(r => r.status)"""
                        )
                        cdp.navigate(f"{url}/?rev=clean")
                    res = cdp.eval_json(
                        """(() => {
                            const delBtn = document.querySelector('#__comments_list button[data-action="delete"]');
                            const dlg = document.getElementById('__confirm_delete_dialog');
                            const confirmBtn = document.getElementById('__confirm_delete_btn');
                            const cancelBtn = dlg.querySelector('[data-dialog-close]:not(.\\__dg_icon_btn)');
                            delBtn.click();
                            const dlgOpen = dlg.open;
                            const confirmRadius = getComputedStyle(confirmBtn).borderRadius;
                            confirmBtn.click();
                            return { dlgOpen, confirmRadius };
                        })()"""
                    )
                    cdp.wait_until(
                        lambda: cdp.eval_json(
                            "Boolean(document.querySelector('#__dg_toast_container .__dg_toast')?.textContent.includes('Comment deleted'))"
                        ),
                        "Comment deleted toast",
                    )
                    toast_res = cdp.eval_json(
                        """(() => {
                            const toast = document.querySelector('#__dg_toast_container .__dg_toast');
                            const msg = toast ? toast.textContent.trim() : '';
                            if (toast) toast.querySelector('.__dg_toast_main').click();
                            const histDlg = document.getElementById('__dg_toast_history');
                            return { msg, histOpen: histDlg.open, histCount: histDlg.querySelectorAll('.__dg_toast_history_item').length };
                        })()"""
                    )
                    self.assertTrue(res["dlgOpen"])
                    self.assertEqual(res["confirmRadius"], "0px")
                    self.assertIn("Comment deleted", toast_res["msg"])
                    self.assertTrue(toast_res["histOpen"])
                    self.assertGreaterEqual(toast_res["histCount"], 1)
                    self.assertEqual(cdp.exceptions, [])
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def test_ctrl_enter_posts_comment_and_reply(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td) / "sample"
            shutil.copytree(EXAMPLE_DIR, tmp_dir)
            port = find_free_port()
            url = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, str(SERVER_SCRIPT), str(tmp_dir), "--port", str(port)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(40):
                    try:
                        urllib.request.urlopen(f"{url}/", timeout=1)
                        break
                    except Exception:
                        time.sleep(0.1)
                with CDPClient(self.chrome_bin, 1440, 900) as cdp:
                    cdp.navigate(f"{url}/?rev=clean")
                    # Open new comment composer via selecting text and clicking selection button
                    opened = cdp.eval_json(
                        """(() => {
                            const h = document.querySelector('h1, h2, p');
                            if (!h || !h.firstChild) return false;
                            const range = document.createRange();
                            range.selectNodeContents(h);
                            const sel = window.getSelection();
                            sel.removeAllRanges();
                            sel.addRange(range);
                            h.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
                            const btn = document.getElementById('__selection_comment_btn');
                            if (!btn || btn.style.display === 'none') return false;
                            btn.click();
                            return document.getElementById('__new_comment_box').style.display !== 'none';
                        })()"""
                    )
                    self.assertTrue(opened, "Expected selection comment composer to open")
                    # Post new comment using Ctrl+Enter
                    cdp.eval_json(
                        """(() => {
                            const ta = document.getElementById('__new_comment_text');
                            ta.value = 'Posted with Ctrl+Enter';
                            ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true }));
                            return true;
                        })()"""
                    )
                    for _ in range(30):
                        found = cdp.eval_json("document.getElementById('__comments_list').textContent.includes('Posted with Ctrl+Enter')")
                        if found:
                            break
                        time.sleep(0.1)
                    self.assertTrue(found, "New comment was not posted by Ctrl+Enter")
                    # Open reply box and post reply using Ctrl+Enter
                    cdp.eval_json(
                        """(() => {
                            const cards = Array.from(document.querySelectorAll('#__comments_list .c-card'));
                            const card = cards.find(c => c.textContent.includes('Posted with Ctrl+Enter'));
                            card.querySelector('button[data-action="reply"]').click();
                            const ta = card.querySelector('.c-reply-form textarea');
                            ta.value = 'Reply via Ctrl+Enter';
                            ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true }));
                            return true;
                        })()"""
                    )
                    for _ in range(30):
                        reply_found = cdp.eval_json("document.getElementById('__comments_list').textContent.includes('Reply via Ctrl+Enter')")
                        if reply_found:
                            break
                        time.sleep(0.1)
                    self.assertTrue(reply_found, "Reply was not posted by Ctrl+Enter")
                    self.assertEqual(cdp.exceptions, [])
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def test_zoom_controls_on_html_material_and_hidden_on_pdf(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td) / "sample"
            shutil.copytree(EXAMPLE_DIR, tmp_dir)
            mat_dir = tmp_dir / "materials"
            mat_dir.mkdir(exist_ok=True)
            (mat_dir / "notes.html").write_text(
                "<!doctype html><html><body><p>Sample reference text.</p></body></html>",
                encoding="utf-8",
            )
            pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
            (mat_dir / "doc.pdf").write_bytes(pdf_bytes)
            (mat_dir / "tabs.json").write_text(
                json.dumps([
                    {"id": "notes", "title": "Text Notes", "file": "notes.html"},
                    {"id": "pdfdoc", "title": "PDF Doc", "file": "doc.pdf"},
                ]),
                encoding="utf-8",
            )
            port = find_free_port()
            url = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, str(SERVER_SCRIPT), str(tmp_dir), "--port", str(port)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(40):
                    try:
                        urllib.request.urlopen(f"{url}/", timeout=1)
                        break
                    except Exception:
                        time.sleep(0.1)
                with CDPClient(self.chrome_bin, 1440, 900) as cdp:
                    cdp.navigate(f"{url}/?rev=clean")
                    # Bump My Work zoom to 120% first
                    cdp.eval_json("""(() => {
                        const inc = document.querySelector('#__zoom_controls button[data-zoom="in"]');
                        inc.click(); inc.click();
                        return true;
                    })()""")
                    # Switch to HTML material tab
                    cdp.eval_json("(document.querySelector('#__top_tablist button[data-tab=\"notes\"]').click(), true)")
                    for _ in range(30):
                        ready = cdp.eval_json("""(() => {
                            const f = document.querySelector('#__material_viewer iframe.active');
                            return !!(f && f.contentDocument && f.contentDocument.readyState === 'complete');
                        })()""")
                        if ready:
                            break
                        time.sleep(0.1)
                    html_res = cdp.eval_json("""(() => {
                        const zc = document.getElementById('__zoom_controls');
                        const lbl = document.getElementById('__zoom_label');
                        const inc = zc.querySelector('button[data-zoom="in"]');
                        const rst = zc.querySelector('button[data-zoom="reset"]');
                        const f = document.querySelector('#__material_viewer iframe.active');
                        const disp = getComputedStyle(zc).display;
                        const zIndex = getComputedStyle(zc).zIndex;
                        const labelBefore = lbl.textContent;
                        inc.click();
                        const labelAfterIn = lbl.textContent;
                        const iframeZoomIn = f.contentDocument.documentElement.style.zoom;
                        rst.click();
                        const labelAfterReset = lbl.textContent;
                        const iframeZoomReset = f.contentDocument.documentElement.style.zoom;
                        return { disp, zIndex, labelBefore, labelAfterIn, iframeZoomIn, labelAfterReset, iframeZoomReset };
                    })()""")
                    self.assertNotEqual(html_res["disp"], "none")
                    self.assertEqual(html_res["zIndex"], "10002")
                    self.assertEqual(html_res["labelBefore"], "100%")
                    self.assertEqual(html_res["labelAfterIn"], "110%")
                    self.assertIn(html_res["iframeZoomIn"], ("1.1", "1.10"))
                    self.assertEqual(html_res["labelAfterReset"], "100%")
                    self.assertEqual(html_res["iframeZoomReset"], "")

                    # Return to My Work -> restores 120%
                    work_lbl = cdp.eval_json("""(() => {
                        document.querySelector('#__top_tablist button[data-tab="work"]').click();
                        return document.getElementById('__zoom_label').textContent;
                    })()""")
                    self.assertEqual(work_lbl, "120%")

                    # Switch to PDF tab -> zoom controls hidden
                    pdf_disp = cdp.eval_json("""(() => {
                        document.querySelector('#__top_tablist button[data-tab="pdfdoc"]').click();
                        return getComputedStyle(document.getElementById('__zoom_controls')).display;
                    })()""")
                    self.assertEqual(pdf_disp, "none")
                    self.assertEqual(cdp.exceptions, [])
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def test_two_col_spread_mode_scroll_sync(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td) / "sample"
            shutil.copytree(EXAMPLE_DIR, tmp_dir)
            mat_dir = tmp_dir / "materials"
            mat_dir.mkdir(exist_ok=True)
            paras = "".join(
                f"<p style='margin: 0 0 28px; font-size: 16px; line-height: 1.6;'>Paragraph {i}: Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor incididunt ut labore et dolore magna aliqua.</p>"
                for i in range(1, 121)
            )
            (mat_dir / "long.html").write_text(
                f"<!doctype html><html><body style='margin:24px;'>{paras}</body></html>",
                encoding="utf-8",
            )
            pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
            (mat_dir / "doc.pdf").write_bytes(pdf_bytes)
            (mat_dir / "tabs.json").write_text(
                json.dumps([
                    {"id": "long", "title": "Long Text", "file": "long.html"},
                    {"id": "pdfdoc", "title": "PDF Doc", "file": "doc.pdf"},
                ]),
                encoding="utf-8",
            )
            port = find_free_port()
            url = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, str(SERVER_SCRIPT), str(tmp_dir), "--port", str(port)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(40):
                    try:
                        urllib.request.urlopen(f"{url}/", timeout=1)
                        break
                    except Exception:
                        time.sleep(0.1)
                with CDPClient(self.chrome_bin, 1440, 900) as cdp:
                    cdp.navigate(f"{url}/?rev=clean")
                    # Hidden on My Work
                    work_btn_disp = cdp.eval_json(
                        "getComputedStyle(document.getElementById('__mat_twocol_btn')).display"
                    )
                    self.assertEqual(work_btn_disp, "none")

                    # Switch to Long Text tab
                    cdp.eval_json("(document.querySelector('#__top_tablist button[data-tab=\"long\"]').click(), true)")
                    for _ in range(30):
                        ready = cdp.eval_json("""(() => {
                            const f = document.querySelector('#__material_viewer iframe.__mat_frame.active');
                            return !!(f && f.contentDocument && f.contentDocument.readyState === 'complete');
                        })()""")
                        if ready:
                            break
                        time.sleep(0.1)

                    html_btn_disp = cdp.eval_json(
                        "getComputedStyle(document.getElementById('__mat_twocol_btn')).display"
                    )
                    self.assertNotEqual(html_btn_disp, "none")

                    # Enable double column mode
                    cdp.eval_json("(document.getElementById('__mat_twocol_btn').click(), true)")
                    for _ in range(30):
                        ready2 = cdp.eval_json("""(() => {
                            const f2 = document.querySelector('#__material_viewer iframe.__mat_frame_right.active');
                            return !!(f2 && f2.contentDocument && f2.contentDocument.readyState === 'complete' && f2.contentWindow.scrollY > 100);
                        })()""")
                        if ready2:
                            break
                        time.sleep(0.1)

                    layout = cdp.eval_json("""(() => {
                        const btn = document.getElementById('__mat_twocol_btn');
                        const f1 = document.querySelector('#__material_viewer iframe.__mat_frame.active');
                        const f2 = document.querySelector('#__material_viewer iframe.__mat_frame_right.active');
                        const div = document.getElementById('__mat_col_divider');
                        const r1 = f1.getBoundingClientRect();
                        const r2 = f2.getBoundingClientRect();
                        const step = Math.max(100, f1.contentDocument.documentElement.clientHeight - 24);
                        return {
                            bodyClass: document.body.classList.contains('__mat_two_col'),
                            pressed: btn.getAttribute('aria-pressed'),
                            active: btn.classList.contains('active'),
                            divDisp: getComputedStyle(div).display,
                            w1: r1.width,
                            w2: r2.width,
                            r1Right: r1.right,
                            r2Left: r2.left,
                            y1: f1.contentWindow.scrollY,
                            y2: f2.contentWindow.scrollY,
                            step,
                        };
                    })()""")
                    self.assertTrue(layout["bodyClass"])
                    self.assertEqual(layout["pressed"], "true")
                    self.assertTrue(layout["active"])
                    self.assertNotEqual(layout["divDisp"], "none")
                    self.assertAlmostEqual(layout["w1"], 720, delta=4)
                    self.assertAlmostEqual(layout["w2"], 720, delta=4)
                    self.assertAlmostEqual(layout["r2Left"], layout["r1Right"], delta=2)
                    self.assertEqual(layout["y1"], 0)
                    self.assertAlmostEqual(layout["y2"], layout["step"], delta=4)

                    # Scroll left column -> right column syncs to 400 + step
                    time.sleep(0.1)
                    cdp.eval_json("(document.querySelector('#__material_viewer iframe.__mat_frame.active').contentWindow.scrollTo(0, 400), true)")
                    for _ in range(20):
                        y2 = cdp.eval_json("document.querySelector('#__material_viewer iframe.__mat_frame_right.active').contentWindow.scrollY")
                        if abs(y2 - (400 + layout["step"])) <= 4:
                            break
                        time.sleep(0.05)
                    self.assertAlmostEqual(y2, 400 + layout["step"], delta=4)

                    # Scroll right column after guard expires -> left column syncs to 1400 - step
                    time.sleep(0.12)
                    cdp.eval_json("(document.querySelector('#__material_viewer iframe.__mat_frame_right.active').contentWindow.scrollTo(0, 1400), true)")
                    for _ in range(20):
                        y1 = cdp.eval_json("document.querySelector('#__material_viewer iframe.__mat_frame.active').contentWindow.scrollY")
                        if abs(y1 - (1400 - layout["step"])) <= 4:
                            break
                        time.sleep(0.05)
                    self.assertAlmostEqual(y1, 1400 - layout["step"], delta=4)

                    # Zoom in applies to both iframes
                    zoom_res = cdp.eval_json("""(() => {
                        document.querySelector('#__zoom_controls button[data-zoom="in"]').click();
                        const f1 = document.querySelector('#__material_viewer iframe.__mat_frame.active');
                        const f2 = document.querySelector('#__material_viewer iframe.__mat_frame_right.active');
                        return {
                            lbl: document.getElementById('__zoom_label').textContent,
                            z1: f1.contentDocument.documentElement.style.zoom,
                            z2: f2.contentDocument.documentElement.style.zoom,
                        };
                    })()""")
                    self.assertEqual(zoom_res["lbl"], "110%")
                    self.assertIn(zoom_res["z1"], ("1.1", "1.10"))
                    self.assertIn(zoom_res["z2"], ("1.1", "1.10"))

                    # Switch to PDF tab -> double column disabled & button hidden
                    pdf_res = cdp.eval_json("""(() => {
                        document.querySelector('#__top_tablist button[data-tab="pdfdoc"]').click();
                        return {
                            btnDisp: getComputedStyle(document.getElementById('__mat_twocol_btn')).display,
                            bodyClass: document.body.classList.contains('__mat_two_col'),
                        };
                    })()""")
                    self.assertEqual(pdf_res["btnDisp"], "none")
                    self.assertFalse(pdf_res["bodyClass"])

                    # Switch back to Long Text and toggle off double column
                    cdp.eval_json("(document.querySelector('#__top_tablist button[data-tab=\"long\"]').click(), true)")
                    exit_res = cdp.eval_json("""(() => {
                        const btn = document.getElementById('__mat_twocol_btn');
                        btn.click();
                        const f1 = document.querySelector('#__material_viewer iframe.__mat_frame.active');
                        const f2 = document.querySelector('#__material_viewer iframe.__mat_frame_right');
                        return {
                            bodyClass: document.body.classList.contains('__mat_two_col'),
                            pressed: btn.getAttribute('aria-pressed'),
                            w1: f1.getBoundingClientRect().width,
                            f2Disp: f2 ? getComputedStyle(f2).display : 'none',
                        };
                    })()""")
                    self.assertFalse(exit_res["bodyClass"])
                    self.assertEqual(exit_res["pressed"], "false")
                    self.assertAlmostEqual(exit_res["w1"], 1440, delta=4)
                    self.assertEqual(exit_res["f2Disp"], "none")
                    self.assertEqual(cdp.exceptions, [])
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def test_responsive_mobile_320px_no_overflow(self):
        with CDPClient(self.chrome_bin, 900, 800) as cdp:
            for width in (900, 600, 320):
                cdp.set_viewport(width, 800)
                cdp.navigate(
                    f"{self.base_url}/?rev=clean",
                    ready_js=(
                        f"window.innerWidth === {width} "
                        "&& document.querySelector('#__mobile_menu_btn') !== null "
                        "&& document.querySelector('#__mobile_history_drawer') !== null "
                        "&& document.querySelector('#__mobile_menu_btn').getClientRects().length > 0"
                    ),
                )
                r = cdp.eval_json(
                    """(() => {
                        const menuBtn = document.getElementById('__mobile_menu_btn');
                        const menuDisp = getComputedStyle(menuBtn).display;
                        menuBtn.click();
                        const drawer = document.getElementById('__mobile_history_drawer');
                        const drawerOpen = drawer.open;
                        const scrollW = document.documentElement.scrollWidth;
                        const innerW = window.innerWidth;
                        drawer.close();
                        return { menuDisp, drawerOpen, scrollW, innerW };
                    })()"""
                )
                ctx = f"width={width} -> {r}"
                self.assertNotEqual(r["menuDisp"], "none", ctx)
                self.assertTrue(r["drawerOpen"], ctx)
                self.assertLessEqual(r["scrollW"], r["innerW"], ctx)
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

    def test_multi_project_bar_icons_favicon_and_isolation(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            alpha = root / "alpha"
            beta = root / "beta"
            unlisted = root / "unlisted"
            shutil.copytree(EXAMPLE_DIR, alpha)
            beta.mkdir()
            (beta / "index.html").write_text(
                "<!DOCTYPE html><html><head><title>Beta Draft</title></head>"
                "<body><main class='document'><h1>Beta Project</h1><p>Unique beta content here.</p></main></body></html>",
                encoding="utf-8",
            )
            (beta / "comments.json").write_text("[]\n", encoding="utf-8")
            (beta / "materials").mkdir()
            (beta / "materials" / "beta-note.html").write_text(
                "<!DOCTYPE html><html><body><p>Beta reference</p></body></html>",
                encoding="utf-8",
            )
            (beta / "materials" / "tabs.json").write_text(
                json.dumps([{"id": "beta-ref", "title": "Beta Ref", "file": "beta-note.html", "icon": "book-open"}]),
                encoding="utf-8",
            )
            unlisted.mkdir()
            (unlisted / "index.html").write_text("<html><body><main>Unlisted</main></body></html>", encoding="utf-8")

            manifest = root / "projects.json"
            manifest.write_text(
                json.dumps([
                    {"id": "alpha", "title": "Alpha Doc", "path": "alpha", "icon": "file-text"},
                    {"id": "beta", "title": "Beta Doc", "path": "beta", "icon": "scissors"},
                ]),
                encoding="utf-8",
            )

            port = find_free_port()
            url = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, str(SERVER_SCRIPT), str(manifest), "--port", str(port)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(40):
                    try:
                        urllib.request.urlopen(f"{url}/", timeout=1)
                        break
                    except Exception:
                        time.sleep(0.1)

                # Favicon endpoint check
                fav_resp = urllib.request.urlopen(f"{url}/favicon.svg", timeout=5)
                self.assertEqual(fav_resp.status, 200)
                self.assertIn("image/svg+xml", fav_resp.headers.get("Content-Type", ""))
                self.assertIn(b"<svg", fav_resp.read())

                with CDPClient(self.chrome_bin, 1440, 900) as cdp:
                    cdp.navigate(f"{url}/")
                    a_res = cdp.eval_json(
                        """(() => {
                            const fav = document.querySelector('head link[rel="icon"]');
                            const pb = document.getElementById('__project_bar');
                            const tb = document.getElementById('__top_tabs');
                            const hs = document.getElementById('__history_sidebar');
                            const pTabs = Array.from(document.querySelectorAll('#__project_tablist button.proj-tab'));
                            const tTabs = Array.from(document.querySelectorAll('#__top_tablist button.top-tab'));
                            const projBarLabel = document.getElementById('__proj_bar_label');
                            const topBarLabel = document.getElementById('__top_bar_label');
                            const pbr = pb.getBoundingClientRect();
                            const tbr = tb.getBoundingClientRect();
                            const hsr = hs.getBoundingClientRect();
                            return {
                                hasFavicon: !!(fav && fav.getAttribute('href') === '/favicon.svg'),
                                projBarText: projBarLabel ? projBarLabel.textContent.trim() : '',
                                topBarText: topBarLabel ? topBarLabel.textContent.trim() : '',
                                projIds: pTabs.map((b) => b.dataset.project),
                                projTitles: pTabs.map((b) => b.textContent.trim()),
                                tabsHaveNoIcons: pTabs.every((b) => !b.querySelector('svg')) && tTabs.every((b) => !b.querySelector('svg')),
                                projTop: Math.round(pbr.top),
                                projBottom: Math.round(pbr.bottom),
                                topTabsTop: Math.round(tbr.top),
                                topTabsBottom: Math.round(tbr.bottom),
                                histTop: Math.round(hsr.top),
                                hScroll: document.documentElement.scrollWidth > window.innerWidth,
                            };
                        })()"""
                    )
                    self.assertTrue(a_res["hasFavicon"])
                    self.assertEqual(a_res["projBarText"], "Assignments")
                    self.assertEqual(a_res["topBarText"], "Files")
                    self.assertEqual(a_res["projIds"], ["alpha", "beta"])
                    self.assertNotIn("unlisted", a_res["projIds"])
                    self.assertTrue(a_res["tabsHaveNoIcons"])
                    self.assertEqual(a_res["projTop"], 0)
                    self.assertEqual(a_res["topTabsTop"], a_res["projBottom"])
                    self.assertEqual(a_res["histTop"], a_res["topTabsBottom"])
                    self.assertFalse(a_res["hScroll"])

                    # Hover Beta project tab -> preview bar should pop up over current resource tabs
                    cdp.eval_json(
                        """(() => {
                            const betaBtn = document.querySelector('#__project_tablist button[data-project="beta"]');
                            betaBtn.dispatchEvent(new PointerEvent('pointerenter', { bubbles: false }));
                            return true;
                        })()"""
                    )
                    time.sleep(0.15)
                    prev = cdp.eval_json(
                        """(() => {
                            const bar = document.getElementById('__proj_preview_bar');
                            const topBar = document.getElementById('__top_tabs');
                            const links = Array.from(bar.querySelectorAll('a.preview-tab')).map((a) => ({
                                text: a.textContent.trim(),
                                href: a.getAttribute('href'),
                            }));
                            return {
                                open: bar.classList.contains('open'),
                                label: document.getElementById('__proj_preview_label').textContent.trim(),
                                topMatch: Math.round(bar.getBoundingClientRect().top) === Math.round(topBar.getBoundingClientRect().top),
                                links,
                            };
                        })()"""
                    )
                    self.assertTrue(prev["open"])
                    self.assertEqual(prev["label"], "Beta Doc")
                    self.assertTrue(prev["topMatch"])
                    self.assertEqual([l["text"] for l in prev["links"]], ["My Work", "Beta Ref"])
                    self.assertEqual(prev["links"][1]["href"], "/p/beta/?tab=beta-ref")

                    # Click previewed resource tab -> jump directly to Beta Doc on Beta Ref tab
                    cdp.eval_json(
                        """(() => {
                            const links = Array.from(document.querySelectorAll('#__proj_preview_bar a.preview-tab'));
                            links[1].click();
                            return true;
                        })()"""
                    )
                    time.sleep(0.8)
                    b_res = cdp.eval_json(
                        """(() => {
                            const activeProj = document.querySelector('#__project_tablist button.proj-tab[aria-selected="true"]');
                            const activeTopTab = document.querySelector('#__top_tablist button.top-tab[aria-selected="true"]');
                            const topTabs = Array.from(document.querySelectorAll('#__top_tablist button.top-tab')).map((b) => b.textContent.trim());
                            const h1 = document.querySelector('main h1')?.textContent.trim();
                            return {
                                pathname: location.pathname,
                                activeProjId: activeProj ? activeProj.dataset.project : null,
                                activeTopTabId: activeTopTab ? activeTopTab.dataset.tab : null,
                                topTabs,
                                h1,
                                viewingMaterial: document.body.classList.contains('__viewing_material'),
                                commentCount: document.getElementById('__comments_count').textContent.trim(),
                            };
                        })()"""
                    )
                    self.assertEqual(b_res["pathname"], "/p/beta/")
                    self.assertEqual(b_res["activeProjId"], "beta")
                    self.assertEqual(b_res["activeTopTabId"], "beta-ref")
                    self.assertTrue(b_res["viewingMaterial"])
                    self.assertEqual(b_res["h1"], "Beta Project")
                    self.assertEqual(b_res["topTabs"], ["My Work", "Beta Ref"])
                    self.assertEqual(b_res["commentCount"], "0 / 0")

                    # Check 320px responsive no horizontal overflow in multi-project mode
                    cdp.set_viewport(320, 800)
                    cdp.navigate(f"{url}/p/beta/", wait_s=0.5)
                    mob = cdp.eval_json("({ scrollW: document.documentElement.scrollWidth, innerW: window.innerWidth })")
                    self.assertLessEqual(mob["scrollW"], mob["innerW"])
                    self.assertEqual(cdp.exceptions, [])
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()


if __name__ == "__main__":
    unittest.main()
