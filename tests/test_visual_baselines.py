"""Checked-in visual regression baseline suite (8 synthetic screenshots)."""

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from support.cdp import CDPClient
from support.server import find_chrome, running_server
from support.visual import compare_with_baseline, disable_animations

SHELL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Visual Baseline</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: "Liberation Serif", Georgia, serif;
      font-size: 12pt;
      line-height: 1.5;
    }}
    main.document {{
      max-width: 820px;
      margin: 0 auto;
      background: #ffffff;
      color: #111827;
      padding: 64px;
    }}
    h1 {{ font-size: 18pt; margin: 0 0 10px; }}
    h2 {{ font-size: 13pt; margin: 16px 0 8px; }}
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


class TestVisualBaselines(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chrome_bin = find_chrome()
        if not cls.chrome_bin:
            raise unittest.SkipTest("Chromium/Chrome not found")
        cls.tmp_root = Path(tempfile.mkdtemp(prefix="live-doc-vis-"))
        cls.cdp = CDPClient(cls.chrome_bin, 1440, 900)
        cls.cdp.__enter__()

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "cdp", None):
            cls.cdp.__exit__(None, None, None)
        if getattr(cls, "tmp_root", None):
            shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def _make_project(self, name: str, body: str, *, comments=None, materials=None) -> Path:
        d = self.tmp_root / name
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
        (d / "index.html").write_text(SHELL.format(body=body), encoding="utf-8")
        (d / "comments.json").write_text(json.dumps(comments or []), encoding="utf-8")
        if materials:
            md = d / "materials"
            md.mkdir(exist_ok=True)
            tabs = []
            for idx, (fname, content) in enumerate(materials.items()):
                (md / fname).write_text(content, encoding="utf-8")
                tabs.append({"id": f"m{idx}", "title": fname.replace(".html", "").title(), "file": fname})
            (md / "tabs.json").write_text(json.dumps(tabs), encoding="utf-8")
        return d

    def _set_theme(self, mode: str):
        for _ in range(4):
            cur = self.cdp.eval_json("document.documentElement.dataset.themeMode")
            if cur == mode:
                break
            self.cdp.eval_json("(document.getElementById('__mat_dark_btn').click(), true)")
        self.cdp.wait_layout_stable()

    def _reset_session(self, width: int = 1440, height: int = 900):
        self.cdp.set_viewport(width, height)
        try:
            self.cdp.eval_json("(localStorage.clear(), sessionStorage.clear(), true)")
        except Exception:
            pass

    def _sample_body(self, *, over_limit: bool = False) -> str:
        word_count = 65 if over_limit else 40
        words = " ".join(f"sample{i}" for i in range(1, word_count + 1))
        extra = "".join(
            f"<p>Paragraph {i}: Deterministic synthetic copy used for visual baseline verification.</p>"
            for i in range(1, 18)
        )
        return (
            "<h1>Sample Document Title</h1>"
            f'<section data-limit-label="Intro" data-limit-exclude="h2" data-word-min="20" data-word-max="55">'
            f"<h2>Overview</h2><p>{words}.</p></section>"
            f"<section><h2>Details</h2>{extra}</section>"
        )

    def test_visual_draft_light(self):
        self._reset_session()
        proj = self._make_project("draft-light", self._sample_body())
        with running_server(proj) as (url, *_):
            self.cdp.navigate(f"{url}/?rev=clean")
            disable_animations(self.cdp)
            self._set_theme("light")
            compare_with_baseline(self, "draft-light", self.cdp.screenshot_bytes())

    def test_visual_draft_dark(self):
        self._reset_session()
        proj = self._make_project("draft-dark", self._sample_body())
        with running_server(proj) as (url, *_):
            self.cdp.navigate(f"{url}/?rev=clean")
            disable_animations(self.cdp)
            self._set_theme("dark")
            compare_with_baseline(self, "draft-dark", self.cdp.screenshot_bytes())

    def test_visual_pages_letter_light(self):
        self._reset_session()
        proj = self._make_project("pages-letter-light", self._sample_body(over_limit=False))
        with running_server(proj) as (url, *_):
            self.cdp.navigate(f"{url}/?rev=clean")
            disable_animations(self.cdp)
            self._set_theme("light")
            self.cdp.eval_json("(document.getElementById('__page_breaks_btn').click(), true)")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.body.classList.contains('__paged_active')"),
                "Pages active",
            )
            self.cdp.wait_layout_stable()
            compare_with_baseline(self, "pages-letter-light", self.cdp.screenshot_bytes())

    def test_visual_pages_a4_dark(self):
        self._reset_session()
        proj = self._make_project("pages-a4-dark", self._sample_body(over_limit=True))
        with running_server(proj) as (url, *_):
            self.cdp.navigate(f"{url}/?rev=clean")
            disable_animations(self.cdp)
            self._set_theme("dark")
            self.cdp.eval_json("(document.getElementById('__page_breaks_btn').click(), true)")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.body.classList.contains('__paged_active')"),
                "Pages active",
            )
            self.cdp.eval_json("""(() => {
                document.getElementById('__page_settings_btn').click();
                const inp = document.getElementById('__ps_paper_input');
                inp.focus(); inp.click();
                return true;
            })()""")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.querySelectorAll('#__ps_paper_list [role=\"option\"]').length > 0"),
                "paper menu open",
            )
            self.cdp.eval_json("""(() => {
                const opt = Array.from(document.querySelectorAll('#__ps_paper_list [role="option"]'))
                    .find(o => o.textContent.toLowerCase().includes('a4'));
                opt.click();
                document.getElementById('__page_settings_btn').click();
                return true;
            })()""")
            self.cdp.wait_layout_stable()
            compare_with_baseline(self, "pages-a4-dark", self.cdp.screenshot_bytes())

    def test_visual_pages_zoom_130(self):
        self._reset_session()
        proj = self._make_project("pages-zoom-130", self._sample_body(over_limit=False))
        with running_server(proj) as (url, *_):
            self.cdp.navigate(f"{url}/?rev=clean")
            disable_animations(self.cdp)
            self._set_theme("light")
            self.cdp.eval_json("(document.getElementById('__page_breaks_btn').click(), true)")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.body.classList.contains('__paged_active')"),
                "Pages active",
            )
            self.cdp.eval_json("""(() => {
                const inc = document.querySelector('#__zoom_controls button[data-zoom="in"]');
                inc.click(); inc.click(); inc.click();
                return true;
            })()""")
            self.cdp.wait_layout_stable()
            compare_with_baseline(self, "pages-zoom-130", self.cdp.screenshot_bytes())

    def test_visual_diff_view_light(self):
        self._reset_session()
        v1 = "<h1>Revision Demo</h1><p>Original opening sentence that stays here.</p><p>Old second line removed later.</p>"
        v2 = "<h1>Revision Demo</h1><p>Original opening sentence that stays here.</p><p>New improved second line added now.</p>"
        proj = self._make_project("diff-view-light", v1)
        with running_server(proj) as (url, *_):
            time.sleep(0.25)
            (proj / "index.html").write_text(SHELL.format(body=v2), encoding="utf-8")
            time.sleep(0.35)
            self.cdp.navigate(f"{url}/")
            disable_animations(self.cdp)
            self._set_theme("light")
            self.cdp.wait_layout_stable()
            compare_with_baseline(self, "diff-view-light", self.cdp.screenshot_bytes())

    def test_visual_material_spread_dark(self):
        self._reset_session()
        paras = "".join(
            f"<p>Reference line {i:02d}: Clean two-column reading layout verification text.</p>"
            for i in range(1, 91)
        )
        ref_html = (
            '<!doctype html><html><head><style>:root{color-scheme:light;}'
            'body{background:#fff;color:#111;margin:24px;font:16px "Liberation Serif",Georgia,serif;line-height:1.5;}'
            f"</style></head><body>{paras}</body></html>"
        )
        proj = self._make_project(
            "material-spread-dark",
            "<p>Draft placeholder.</p>",
            materials={"reference.html": ref_html},
        )
        with running_server(proj) as (url, *_):
            self.cdp.navigate(f"{url}/?rev=clean")
            disable_animations(self.cdp)
            self._set_theme("dark")
            self.cdp.eval_json("(document.querySelector('#__top_tablist button[data-tab=\"m0\"]').click(), true)")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "!!document.querySelector('#__material_viewer iframe.__mat_frame.active')?.contentDocument?.readyState"
                ),
                "material iframe ready",
            )
            self.cdp.eval_json("(document.getElementById('__mat_twocol_btn').click(), true)")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const f2 = document.querySelector('#__material_viewer iframe.__mat_frame_right.active');
                    return !!(f2 && f2.contentDocument && f2.contentDocument.readyState === 'complete' && f2.contentWindow.scrollY > 100);
                })()"""),
                "spread right iframe synced",
            )
            self.cdp.wait_layout_stable()
            compare_with_baseline(self, "material-spread-dark", self.cdp.screenshot_bytes())

    def test_visual_mobile_360_drawer(self):
        self._reset_session(360, 800)
        proj = self._make_project("mobile-360-drawer", self._sample_body())
        with running_server(proj) as (url, *_):
            self.cdp.navigate(
                f"{url}/?rev=clean",
                ready_js="window.innerWidth === 360 && document.getElementById('__mobile_menu_btn') !== null",
            )
            disable_animations(self.cdp)
            self._set_theme("light")
            self.cdp.eval_json("(document.getElementById('__mobile_menu_btn').click(), true)")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__mobile_history_drawer').open"),
                "mobile drawer open",
            )
            self.cdp.wait_layout_stable()
            compare_with_baseline(self, "mobile-360-drawer", self.cdp.screenshot_bytes())


if __name__ == "__main__":
    unittest.main()
