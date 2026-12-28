"""Independent PDF export, browser print, Git ZIP, and Pillow pixel-level tests."""

import io
import json
import shutil
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image

from support.cdp import CDPClient
from support.pdf import inspect_pdf_bytes
from support.server import find_chrome, running_server


SHELL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Export Visual Fixture</title>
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


def avg_rgb(png_bytes: bytes, box: tuple[int, int, int, int] | None = None) -> tuple[float, float, float]:
    with Image.open(io.BytesIO(png_bytes)) as im:
        rgb = im.convert("RGB")
        if box:
            rgb = rgb.crop(box)
        pixels = list(rgb.get_flattened_data())
        n = max(1, len(pixels))
        return (
            sum(p[0] for p in pixels) / n,
            sum(p[1] for p in pixels) / n,
            sum(p[2] for p in pixels) / n,
        )


def pixel_diff_ratio(png_a: bytes, png_b: bytes, box: tuple[int, int, int, int] | None = None) -> float:
    with Image.open(io.BytesIO(png_a)) as ia, Image.open(io.BytesIO(png_b)) as ib:
        ra = ia.convert("RGB")
        rb = ib.convert("RGB")
        if box:
            ra = ra.crop(box)
            rb = rb.crop(box)
        pa = list(ra.get_flattened_data())
        pb = list(rb.get_flattened_data())
        changed = sum(1 for a, b in zip(pa, pb) if abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2]) > 24)
        return changed / max(1, len(pa))


class TestExportAndVisual(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chrome_bin = find_chrome()
        if not cls.chrome_bin:
            raise unittest.SkipTest("Chromium/Chrome not found")
        cls.tmp_root = Path(tempfile.mkdtemp(prefix="live-doc-export-"))
        cls.cdp = CDPClient(cls.chrome_bin, 1440, 900)
        cls.cdp.__enter__()

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "cdp", None):
            cls.cdp.__exit__(None, None, None)
        if getattr(cls, "tmp_root", None):
            shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def _make_project(self, name: str, body: str, materials: dict | None = None) -> Path:
        d = self.tmp_root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(SHELL.format(body=body), encoding="utf-8")
        (d / "comments.json").write_text("[]", encoding="utf-8")
        if materials:
            md = d / "materials"
            md.mkdir(exist_ok=True)
            tabs = []
            for idx, (fname, content) in enumerate(materials.items()):
                (md / fname).write_text(content, encoding="utf-8")
                tabs.append({"id": f"m{idx}", "title": fname, "file": fname})
            (md / "tabs.json").write_text(json.dumps(tabs), encoding="utf-8")
        return d

    def test_export_pdf_semantic_and_visual_oracle(self):
        paras = [f"<p>Export line {i:03d}: UNIQUE_EXPORT_MARKER_{i:03d}.</p>" for i in range(1, 46)]
        proj = self._make_project("pdf-oracle", "".join(paras))
        with running_server(proj) as (url, _port, _proc, _stderr):
            letter_pdf = urllib.request.urlopen(f"{url}/__export.pdf?paper=letter&margin=0.75", timeout=25).read()
            l_info = inspect_pdf_bytes(letter_pdf)
            self.assertGreaterEqual(l_info["pages"], 1)
            self.assertAlmostEqual(l_info["width_pt"], 612.0, delta=3.0)
            self.assertAlmostEqual(l_info["height_pt"], 792.0, delta=3.0)
            self.assertIn("UNIQUE_EXPORT_MARKER_001", l_info["text"])
            self.assertIn("UNIQUE_EXPORT_MARKER_045", l_info["text"])
            self.assertNotIn("Edit History", l_info["text"])
            self.assertTrue(all(r > 0.005 for r in l_info["page_nonwhite_ratios"]), l_info["page_nonwhite_ratios"])

            a4_pdf = urllib.request.urlopen(f"{url}/__export.pdf?paper=a4&margin=1.0&font=system", timeout=25).read()
            a_info = inspect_pdf_bytes(a4_pdf)
            self.assertAlmostEqual(a_info["width_pt"], 595.0, delta=3.0)
            self.assertAlmostEqual(a_info["height_pt"], 842.0, delta=3.0)
            self.assertIn("UNIQUE_EXPORT_MARKER_045", a_info["text"])

    def test_browser_print_to_pdf_from_pages_mode(self):
        paras = [f"<p>Browser print line {i:02d}: PRINT_ONLY_SENTINEL_{i:02d}.</p>" for i in range(1, 36)]
        proj = self._make_project("browser-print", "".join(paras))
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            self.cdp.click_element("#__page_breaks_btn")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.body.classList.contains('__paged_active')"),
                "Pages active before print",
            )
            self.cdp.wait_layout_stable()
            pdf_bytes = self.cdp.print_to_pdf_bytes("letter")
            info = inspect_pdf_bytes(pdf_bytes)
            self.assertGreaterEqual(info["pages"], 1)
            self.assertEqual(info["text"].count("PRINT_ONLY_SENTINEL_01"), 1)
            self.assertEqual(info["text"].count("PRINT_ONLY_SENTINEL_35"), 1)
            self.assertNotIn("Pages: On", info["text"])
            self.assertNotIn("Edit History", info["text"])

    def test_export_git_zip_contents(self):
        root = self.tmp_root / "zip-parent"
        root.mkdir(exist_ok=True)
        sibling = root / "unrelated.txt"
        sibling.write_text("MUST_NOT_BE_IN_ZIP", encoding="utf-8")
        proj = root / "doc"
        proj.mkdir(exist_ok=True)
        (proj / "index.html").write_text(SHELL.format(body="<p>Zip doc.</p>"), encoding="utf-8")
        (proj / "comments.json").write_text("[]", encoding="utf-8")
        with running_server(proj) as (url, _port, _proc, _stderr):
            zbytes = urllib.request.urlopen(f"{url}/__export.git.zip", timeout=10).read()
            with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
                names = zf.namelist()
                self.assertTrue(any(n.endswith("index.html") for n in names), names)
                self.assertTrue(any("/.git/" in n for n in names), names)
                self.assertFalse(any("unrelated.txt" in n for n in names), names)

    def test_visual_pixels_contrast_zoom_and_spread(self):
        paras = [f"<p>Visual line {i:02d}: sharp contrast and spread verification text.</p>" for i in range(1, 91)]
        mat_html = (
            "<!doctype html><html><head><style>:root{color-scheme:light;}body{background:#fff;color:#111;margin:24px;font:16px Georgia,serif;}</style></head>"
            f"<body>{''.join(paras)}</body></html>"
        )
        proj = self._make_project(
            "visual-pixels",
            f'<section data-word-max="200">{"".join(paras[:20])}</section>',
            materials={"ref.html": mat_html},
        )
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            # Force Light then Dark and verify painted background luminance truly flips
            while self.cdp.eval_json("document.documentElement.dataset.themeMode") != "light":
                self.cdp.click_element("#__mat_dark_btn")
                self.cdp.wait_layout_stable()
            light_png = self.cdp.screenshot_bytes()
            light_bg = avg_rgb(light_png, (260, 120, 420, 260))

            self.cdp.click_element("#__mat_dark_btn")
            self.cdp.wait_layout_stable()
            dark_png = self.cdp.screenshot_bytes()
            dark_bg = avg_rgb(dark_png, (260, 120, 420, 260))
            self.assertGreater(sum(light_bg) / 3, 180, f"Light mode bg too dark: {light_bg}")
            self.assertLess(sum(dark_bg) / 3, 70, f"Dark mode bg too bright: {dark_bg}")

            # Zoom 100% -> 130% in Pages: On must visibly change pixels inside document region
            self.cdp.click_element("#__page_breaks_btn")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.body.classList.contains('__paged_active')"),
                "Pages on for pixel zoom check",
            )
            self.cdp.wait_layout_stable()
            z100_png = self.cdp.screenshot_bytes()
            for _ in range(3):
                self.cdp.click_element('#__zoom_controls button[data-zoom="in"]')
            self.cdp.wait_layout_stable()
            z130_png = self.cdp.screenshot_bytes()
            diff_ratio = pixel_diff_ratio(z100_png, z130_png, (240, 80, 1080, 860))
            self.assertGreater(diff_ratio, 0.05, f"Zoom 100->130 barely changed pixels ({diff_ratio:.4f})")

            # Double-column spread in dark mode must paint dark on BOTH left & right halves (no white double-inversion!)
            self.cdp.click_element('#__top_tablist button[data-tab="m0"]')
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const f = document.querySelector('#__material_viewer iframe.__mat_frame.active');
                    return !!(f && f.contentDocument && f.contentDocument.readyState === 'complete');
                })()"""),
                "material iframe loaded",
            )
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "Math.abs(document.getElementById('__zoom_controls').getBoundingClientRect().right - (document.documentElement.clientWidth - 22)) < 4"
                ),
                "zoom controls finished sliding to material position",
            )
            if not self.cdp.eval_json("document.body.classList.contains('__mat_two_col')"):
                self.cdp.click_element("#__mat_twocol_btn")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const f2 = document.querySelector('#__material_viewer iframe.__mat_frame_right.active');
                    return !!(f2 && f2.contentDocument && f2.contentDocument.readyState === 'complete' && f2.contentWindow.scrollY > 100);
                })()"""),
                "right spread iframe synced",
            )
            self.cdp.wait_layout_stable()
            spread_png = self.cdp.screenshot_bytes()
            left_avg = avg_rgb(spread_png, (100, 200, 620, 700))
            right_avg = avg_rgb(spread_png, (820, 200, 1340, 700))
            self.assertLess(sum(left_avg) / 3, 75, f"Spread left half unexpectedly bright (double-inversion?): {left_avg}")
            self.assertLess(sum(right_avg) / 3, 75, f"Spread right half unexpectedly bright (double-inversion?): {right_avg}")


if __name__ == "__main__":
    unittest.main()
