"""Cross-browser headless Firefox (WebDriver BiDi) regression tests."""

import io
import json
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path

from PIL import Image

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
            # Pages: Off zoom scales text while keeping left padding steady
            off_100 = self.ff.eval_json("""(() => {
                const m = document.querySelector('body > main.document');
                const p = m.querySelector('p');
                const r = document.createRange(); r.selectNodeContents(p);
                return { padL: p.getBoundingClientRect().left - m.getBoundingClientRect().left, lineH: r.getClientRects()[0].height };
            })()""")
            self.ff.eval_json("""(() => {
                const inc = document.querySelector('#__zoom_controls button[data-zoom="in"]');
                inc.click(); inc.click(); inc.click();
                return true;
            })()""")
            self.ff.wait_layout_stable()
            off_130 = self.ff.eval_json("""(() => {
                const m = document.querySelector('body > main.document');
                const p = m.querySelector('p');
                const r = document.createRange(); r.selectNodeContents(p);
                return { padL: p.getBoundingClientRect().left - m.getBoundingClientRect().left, lineH: r.getClientRects()[0].height };
            })()""")
            self.assertGreater(off_130["lineH"], off_100["lineH"] * 1.15, f"FF Pages:Off zoom failed: {off_100} -> {off_130}")
            self.assertAlmostEqual(off_130["padL"], off_100["padL"], delta=4.5, msg=f"FF Pages:Off margin bloated: {off_100} -> {off_130}")

            # Reset and turn Pages: On
            self.ff.eval_json("(document.querySelector('#__zoom_controls button[data-zoom=\"reset\"]').click(), document.getElementById('__page_breaks_btn').click(), true)")
            self.ff.wait_until(
                lambda: self.ff.eval_json("document.body.classList.contains('__paged_active')"),
                "FF Pages: On",
            )
            self.ff.wait_layout_stable()
            data = assert_pagination_integrity(self, self.ff, expect_probes=probes, label="ff-nested-div")
            self.assertGreaterEqual(len(data["sheets"]), 5)

            # Pages: On zoom 100% -> 130% scales sheet width and text line height in Firefox
            p100 = self.ff.eval_json("""(() => {
                const s = document.querySelector('#__paged_view .__page_sheet');
                const p = s.querySelector('.__page_clone p');
                const r = document.createRange(); r.selectNodeContents(p);
                return { w: s.getBoundingClientRect().width, lineH: r.getClientRects()[0].height };
            })()""")
            self.ff.eval_json("""(() => {
                const inc = document.querySelector('#__zoom_controls button[data-zoom="in"]');
                inc.click(); inc.click(); inc.click();
                return true;
            })()""")
            self.ff.wait_layout_stable()
            p130 = self.ff.eval_json("""(() => {
                const s = document.querySelector('#__paged_view .__page_sheet');
                const p = s.querySelector('.__page_clone p');
                const r = document.createRange(); r.selectNodeContents(p);
                return { w: s.getBoundingClientRect().width, lineH: r.getClientRects()[0].height };
            })()""")
            self.assertGreater(p130["w"], p100["w"] * 1.2, f"FF Pages:On sheet did not zoom: {p100} -> {p130}")
            self.assertGreater(p130["lineH"], p100["lineH"] * 1.2, f"FF Pages:On lineH did not zoom: {p100} -> {p130}")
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
            # Post a comment via API before navigating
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
            # Force Light then Dark and verify painted pixels
            for _ in range(4):
                if self.ff.eval_json("document.documentElement.dataset.themeMode") == "light":
                    break
                self.ff.eval_json("(document.getElementById('__mat_dark_btn').click(), true)")
            self.ff.wait_layout_stable()
            light_luma = avg_rgb(self.ff.screenshot_bytes(), (260, 140, 420, 260))

            self.ff.eval_json("(document.getElementById('__mat_dark_btn').click(), true)")
            self.ff.wait_layout_stable()
            dark_luma = avg_rgb(self.ff.screenshot_bytes(), (260, 140, 420, 260))
            self.assertGreater(light_luma, 180)
            self.assertLess(dark_luma, 70)

            # Verify comment mark exists in Pages: On clone in Firefox
            if not self.ff.eval_json("document.body.classList.contains('__show_page_breaks')"):
                self.ff.eval_json("(document.getElementById('__page_breaks_btn').click(), true)")
            self.ff.wait_until(
                lambda: self.ff.eval_json("document.body.classList.contains('__paged_active')"),
                "FF Pages: On for comment mark",
            )
            has_mark = self.ff.eval_json("!!document.querySelector('#__paged_view mark.__comment_hl')")
            self.assertTrue(has_mark)

            # Switch to HTML material tab and enable double-column spread
            self.ff.eval_json("(document.querySelector('#__top_tablist button[data-tab=\"ref\"]').click(), true)")
            self.ff.wait_until(
                lambda: self.ff.eval_json(
                    "!!document.querySelector('#__material_viewer iframe.__mat_frame.active')?.contentDocument?.readyState"
                ),
                "FF ref iframe loaded",
            )
            if not self.ff.eval_json("document.body.classList.contains('__mat_two_col')"):
                self.ff.eval_json("(document.getElementById('__mat_twocol_btn').click(), true)")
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


if __name__ == "__main__":
    unittest.main()
