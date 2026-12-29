"""Cross-browser headless Firefox (WebDriver BiDi) regression tests."""

import io
import json
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path

from PIL import Image

from support.doc import doc_eval, turn_pages_on, wait_ready, wait_render_after
from support.firefox import FirefoxBiDiClient, find_firefox
from support.pagination import assert_pagination_integrity
from support.server import running_server


SHELL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Firefox Fixture</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: Georgia, serif; font-size: 12pt; line-height: 1.5; }}
    main.document {{ max-width: 820px; margin: 0 auto; background: #fff; color: #111; padding: 72px; }}
    p {{ margin: 0 0 12px; }}
  </style>
</head>
<body>
  <main class="document">
    {body}
  </main>
</body>
</html>
"""


def avg_rgb(png_bytes: bytes, box: tuple[int, int, int, int]) -> float:
    with Image.open(io.BytesIO(png_bytes)) as im:
        pixels = list(im.convert("RGB").crop(box).get_flattened_data())
        return sum(r + g + b for (r, g, b) in pixels) / max(1, len(pixels) * 3)


class TestFirefoxCrossBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ff_bin = find_firefox()
        if not cls.ff_bin:
            raise unittest.SkipTest("Firefox not found")
        cls.tmp_root = Path(tempfile.mkdtemp(prefix="live-doc-ff-tests-"))
        cls.ff = FirefoxBiDiClient(cls.ff_bin, 1440, 900)
        cls.ff.__enter__()

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "ff", None):
            cls.ff.__exit__(None, None, None)
        if getattr(cls, "tmp_root", None):
            shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_firefox_pages_mode_nested_div_and_zoom(self):
        paras = [
            f'<p data-probe="ff-{i:03d}">Firefox speech {i:03d}: Lorem ipsum dolor sit amet, consectetur adipiscing elit.</p>'
            for i in range(1, 121)
        ]
        proj = self.tmp_root / "ff-nested"
        proj.mkdir(parents=True, exist_ok=True)
        (proj / "index.html").write_text(
            SHELL.format(body=f'<section><h2>Script</h2><div class="script-body">{"".join(paras)}</div></section>'),
            encoding="utf-8",
        )
        (proj / "comments.json").write_text("[]", encoding="utf-8")
        probes = [f"ff-{i:03d}" for i in range(1, 121)]

        with running_server(proj) as (url, *_):
            self.ff.navigate(f"{url}/?rev=clean")
            wait_ready(self.ff)

            # Pages: Off zoom scales text while keeping visual left padding steady
            off_100 = self.ff.eval_json("""(() => {
                const doc = window.__ld.getDraftDoc();
                const s = window.__ld.snapshot().effectiveScale;
                const src = doc.getElementById('__ld_source');
                const p = src.querySelector('p');
                const r = doc.createRange(); r.selectNodeContents(p);
                return {
                    padVisualL: (p.getBoundingClientRect().left - src.getBoundingClientRect().left) * s,
                    lineVisualH: r.getClientRects()[0].height * s,
                };
            })()""")
            wait_render_after(
                self.ff,
                "(() => { const inc = document.querySelector('#__zoom_controls button[data-zoom=\"in\"]'); inc.click(); inc.click(); inc.click(); return true; })()",
            )
            off_130 = self.ff.eval_json("""(() => {
                const doc = window.__ld.getDraftDoc();
                const s = window.__ld.snapshot().effectiveScale;
                const src = doc.getElementById('__ld_source');
                const p = src.querySelector('p');
                const r = doc.createRange(); r.selectNodeContents(p);
                return {
                    padVisualL: (p.getBoundingClientRect().left - src.getBoundingClientRect().left) * s,
                    lineVisualH: r.getClientRects()[0].height * s,
                };
            })()""")
            self.assertGreater(off_130["lineVisualH"], off_100["lineVisualH"] * 1.2, f"FF Pages:Off zoom failed: {off_100} -> {off_130}")
            self.assertAlmostEqual(off_130["padVisualL"], off_100["padVisualL"], delta=4.0, msg=f"FF Pages:Off margin bloated: {off_100} -> {off_130}")

            # Reset and turn Pages: On
            wait_render_after(self.ff, "(document.querySelector('#__zoom_controls button[data-zoom=\"reset\"]').click(), true)")
            turn_pages_on(self.ff)
            data = assert_pagination_integrity(self, self.ff, expect_probes=probes, label="ff-nested-div")
            self.assertGreaterEqual(len(data["sheets"]), 5)

            # Pages: On zoom 100% -> 130% scales #__zoom_box width and effectiveScale in Firefox
            p100 = self.ff.eval_json("""(() => ({
                boxW: document.getElementById('__zoom_box').getBoundingClientRect().width,
                scale: window.__ld.snapshot().effectiveScale,
            }))()""")
            wait_render_after(
                self.ff,
                "(() => { const inc = document.querySelector('#__zoom_controls button[data-zoom=\"in\"]'); inc.click(); inc.click(); inc.click(); return true; })()",
            )
            p130 = self.ff.eval_json("""(() => ({
                boxW: document.getElementById('__zoom_box').getBoundingClientRect().width,
                scale: window.__ld.snapshot().effectiveScale,
            }))()""")
            self.assertGreater(p130["boxW"], p100["boxW"] * 1.2, f"FF Pages:On zoom box did not grow: {p100} -> {p130}")
            self.assertGreater(p130["scale"], p100["scale"] * 1.2, f"FF Pages:On scale did not grow: {p100} -> {p130}")
            self.assertEqual(self.ff.exceptions, [])

    def test_firefox_theme_spread_and_comments(self):
        paras = "".join(
            f"<p>Firefox ref line {i:02d}: Dual-column synchronized spread verification text.</p>"
            for i in range(1, 91)
        )
        ref_html = (
            '<!doctype html><html><head><style>:root{color-scheme:light;}'
            'body{background:#fff;color:#111;margin:24px;font:16px Georgia,serif;line-height:1.5;}'
            f"</style></head><body>{paras}</body></html>"
        )
        proj = self.tmp_root / "ff-spread"
        (proj / "materials").mkdir(parents=True, exist_ok=True)
        (proj / "index.html").write_text(
            SHELL.format(body='<p>First unique Firefox quote for comment highlight check.</p>' + "".join(f"<p>Filler {i}</p>" for i in range(40))),
            encoding="utf-8",
        )
        (proj / "comments.json").write_text("[]", encoding="utf-8")
        (proj / "materials" / "ref.html").write_text(ref_html, encoding="utf-8")
        (proj / "materials" / "tabs.json").write_text(
            json.dumps([{"id": "ref", "title": "Ref", "file": "ref.html"}]),
            encoding="utf-8",
        )

        with running_server(proj) as (url, *_):
            req = urllib.request.Request(
                f"{url}/__comments",
                data=json.dumps({
                    "author": "FF",
                    "quote": "First unique Firefox quote for comment highlight check.",
                    "content": "Verified in Firefox",
                }).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 201)

            self.ff.navigate(f"{url}/?rev=clean")
            wait_ready(self.ff)

            for _ in range(4):
                if self.ff.eval_json("document.documentElement.dataset.themeMode") == "light":
                    break
                wait_render_after(self.ff, "(document.getElementById('__mat_dark_btn').click(), true)")
            light_luma = avg_rgb(self.ff.screenshot_bytes(), (260, 140, 420, 260))

            wait_render_after(self.ff, "(document.getElementById('__mat_dark_btn').click(), true)")
            dark_luma = avg_rgb(self.ff.screenshot_bytes(), (260, 140, 420, 260))
            self.assertGreater(light_luma, 180)
            self.assertLess(dark_luma, 70)

            # Verify CSS Custom Highlight registered in Pages: On in Firefox
            turn_pages_on(self.ff)
            has_hl = doc_eval(self.ff, "Boolean(win.CSS && win.CSS.highlights && win.CSS.highlights.size > 0)")
            self.assertTrue(has_hl)

            # Switch to HTML material tab and enable double-column spread
            wait_render_after(self.ff, "(document.querySelector('#__top_tablist button[data-tab=\"ref\"]').click(), true)")
            self.ff.wait_until(
                lambda: self.ff.eval_json(
                    "!!document.querySelector('#__material_viewer iframe.__mat_frame.active')?.contentDocument?.readyState"
                ),
                "FF ref iframe loaded",
            )
            if not self.ff.eval_json("document.body.classList.contains('__mat_two_col')"):
                wait_render_after(self.ff, "(document.getElementById('__mat_twocol_btn').click(), true)")
            self.ff.wait_until(
                lambda: self.ff.eval_json("""(() => {
                    const f2 = document.querySelector('#__material_viewer iframe.__mat_frame_right.active');
                    return !!(f2 && f2.contentDocument && f2.contentDocument.readyState === 'complete' && f2.contentWindow.scrollY > 100);
                })()"""),
                "FF spread right column synced",
            )
            self.ff.wait_layout_stable()
            spread_png = self.ff.screenshot_bytes()
            self.assertLess(avg_rgb(spread_png, (100, 200, 620, 700)), 75)
            self.assertLess(avg_rgb(spread_png, (820, 200, 1340, 700)), 75)
            self.assertEqual(self.ff.exceptions, [])

    def test_firefox_keyboard_shortcuts_across_iframes(self):
        proj = self.tmp_root / "ff-kb"
        (proj / "materials").mkdir(parents=True, exist_ok=True)
        (proj / "index.html").write_text(
            SHELL.format(body="<h1>FF Shortcuts</h1><p>Draft body text for Firefox keyboard testing.</p>"),
            encoding="utf-8",
        )
        (proj / "comments.json").write_text("[]", encoding="utf-8")
        (proj / "materials" / "notes.html").write_text(
            "<!doctype html><html><body><p>Firefox HTML reference notes.</p></body></html>",
            encoding="utf-8",
        )
        (proj / "materials" / "tabs.json").write_text(
            json.dumps([{"id": "notes", "title": "Notes", "file": "notes.html"}]),
            encoding="utf-8",
        )

        def ff_click(x: int, y: int):
            self.ff.call("input.performActions", {
                "context": self.ff.context_id,
                "actions": [{
                    "type": "pointer",
                    "id": "mouse",
                    "parameters": {"pointerType": "mouse"},
                    "actions": [
                        {"type": "pointerMove", "x": x, "y": y},
                        {"type": "pointerDown", "button": 0},
                        {"type": "pointerUp", "button": 0},
                    ],
                }],
            })

        def ff_keys(seq: list[tuple[str, str]]):
            self.ff.call("input.performActions", {
                "context": self.ff.context_id,
                "actions": [{"type": "key", "id": "kbd", "actions": [{"type": t, "value": v} for t, v in seq]}],
            })

        CTRL = "\uE009"
        ESC = "\uE00C"

        with running_server(proj) as (url, *_):
            self.ff.navigate(f"{url}/?rev=clean")
            wait_ready(self.ff)

            # Click inside draft iframe -> Ctrl+K opens Spotlight & focuses input
            ff_click(500, 300)
            ff_keys([("keyDown", CTRL), ("keyDown", "k"), ("keyUp", "k"), ("keyUp", CTRL)])
            self.ff.wait_until(
                lambda: self.ff.eval_json("document.getElementById('__spotlight_dialog').open && document.activeElement?.id === '__spotlight_input'"),
                "FF Ctrl+K from draft iframe",
            )
            ff_keys([("keyDown", ESC), ("keyUp", ESC)])
            self.ff.wait_until(lambda: self.ff.eval_json("!document.getElementById('__spotlight_dialog').open"), "FF Esc closes spotlight")

            # Press '2' -> switches to HTML material tab; click inside HTML material iframe -> Ctrl+K still works!
            ff_keys([("keyDown", "2"), ("keyUp", "2")])
            self.ff.wait_until(
                lambda: self.ff.eval_json("window.__ld.snapshot().activeTab === 'notes' && Boolean(document.querySelector('#__material_viewer iframe.__mat_frame.active')?.contentDocument?.body)"),
                "FF key 2 opens HTML material tab",
            )
            self.ff.wait_layout_stable()
            ff_click(400, 300)
            ff_keys([("keyDown", CTRL), ("keyDown", "k"), ("keyUp", "k"), ("keyUp", CTRL)])
            self.ff.wait_until(
                lambda: self.ff.eval_json("document.getElementById('__spotlight_dialog').open && document.activeElement?.id === '__spotlight_input'"),
                "FF Ctrl+K from sandboxed HTML material iframe",
            )
            ff_keys([("keyDown", ESC), ("keyUp", ESC)])

            # Press '1' from material iframe -> returns to My Work
            ff_click(400, 300)
            ff_keys([("keyDown", "1"), ("keyUp", "1")])
            self.ff.wait_until(lambda: self.ff.eval_json("window.__ld.snapshot().activeTab === 'work'"), "FF key 1 returns to My Work")
            self.assertEqual(self.ff.exceptions, [])


if __name__ == "__main__":
    unittest.main()
