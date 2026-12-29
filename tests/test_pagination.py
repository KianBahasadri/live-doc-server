"""Pagination / Pages-mode regression suite for live-doc-server."""

import shutil
import tempfile
import unittest
from pathlib import Path

from support.cdp import CDPClient
from support.doc import doc_eval, turn_pages_off, turn_pages_on, wait_ready, wait_render_after
from support.generators import generate_document
from support.pagination import assert_pagination_integrity, assert_text_conservation
from support.server import find_chrome, running_server


DOC_SHELL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Pagination Fixture</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 2rem 1rem 4rem;
      background: #f3f4f6;
      color: #111827;
      font-family: Georgia, serif;
      font-size: 12pt;
      line-height: 1.45;
    }}
    main.document {{
      max-width: 820px;
      margin: 0 auto;
      background: #ffffff;
      padding: 72px;
      border: 1px solid #d1d5db;
    }}
    p {{ margin: 0 0 12px; }}
    h1, h2 {{ margin: 0 0 10px; }}
    pre {{ margin: 0 0 12px; font-family: monospace; font-size: 10pt; line-height: 1.35; }}
    table {{ width: 100%; border-collapse: collapse; margin: 0 0 12px; }}
    td, th {{ border: 1px solid #d1d5db; padding: 6px 8px; text-align: left; font-size: 11pt; }}
    .avoid-box {{ break-inside: avoid; page-break-inside: avoid; border: 1px solid #9ca3af; padding: 12px; margin: 0 0 12px; }}
    {extra_css}
  </style>
</head>
<body>
  <main class="document">
    {body}
  </main>
</body>
</html>
"""


def write_fixture(root: Path, name: str, body: str, extra_css: str = "") -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "index.html").write_text(DOC_SHELL.format(body=body, extra_css=extra_css), encoding="utf-8")
    (d / "comments.json").write_text("[]", encoding="utf-8")
    return d


class TestLiveServerPagination(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chrome_bin = find_chrome()
        if not cls.chrome_bin:
            raise unittest.SkipTest("Chromium/Chrome not found")
        cls.tmp_root = Path(tempfile.mkdtemp(prefix="live-doc-pagination-"))
        cls.cdp = CDPClient(cls.chrome_bin, 1440, 900)
        cls.cdp.__enter__()

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "cdp", None):
            cls.cdp.__exit__(None, None, None)
        if getattr(cls, "tmp_root", None):
            shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def _run_fixture(
        self,
        name: str,
        body: str,
        *,
        extra_css: str = "",
        allow_forced_break_gaps: bool = False,
        expect_probes: list[str] | None = None,
        require_exact_one_sheet_for_probes: bool = True,
        check_min_pages: bool = True,
    ):
        fixture_dir = write_fixture(self.tmp_root, name, body, extra_css=extra_css)
        with running_server(fixture_dir) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            turn_pages_on(self.cdp)
            return assert_pagination_integrity(
                self,
                self.cdp,
                allow_forced_break_gaps=allow_forced_break_gaps,
                expect_probes=expect_probes,
                require_exact_one_sheet_for_probes=require_exact_one_sheet_for_probes,
                check_min_pages=check_min_pages,
                label=name,
            )

    def test_pages_nested_div_preserves_all_content(self):
        paras = [
            f'<p data-probe="p-{i:03d}">Speech {i:03d}: Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor incididunt.</p>'
            for i in range(1, 121)
        ]
        body = f'<section><h2>Script</h2><div class="script-body">{"".join(paras)}</div></section>'
        probes = [f"p-{i:03d}" for i in range(1, 121)]
        data = self._run_fixture("nested-div-120", body, expect_probes=probes)
        self.assertGreaterEqual(len(data["sheets"]), 5)

    def test_pages_nested_div_after_intro_heading(self):
        intro = (
            '<section><h2>Intro</h2>'
            '<p data-probe="intro-1">Intro paragraph before the long wrapped script container.</p>'
            '</section>'
        )
        paras = [
            f'<p data-probe="s-{i:03d}">Line {i:03d}: Ut enim ad minim veniam, quis nostrud exercitation ullamco laboris nisi ut aliquip.</p>'
            for i in range(1, 121)
        ]
        body = intro + f'<section><h2>Edited Script</h2><div class="script-body">{"".join(paras)}</div></section>'
        probes = ["intro-1"] + [f"s-{i:03d}" for i in range(1, 121)]
        data = self._run_fixture("nested-div-after-intro", body, expect_probes=probes)
        self.assertGreaterEqual(len(data["sheets"]), 5)

    def test_pages_oversized_first_and_subsequent_blocks(self):
        with self.subTest("single-huge-paragraph"):
            lines = []
            probes = []
            for i in range(1, 121):
                if i in (1, 30, 60, 90, 120):
                    pid = f"hp-{i:03d}"
                    probes.append(pid)
                    lines.append(f'<span data-probe="{pid}">Huge paragraph line {i:03d} with enough words to render cleanly.</span>')
                else:
                    lines.append(f"Huge paragraph line {i:03d} with enough words to render cleanly.")
            body = f"<p>{'<br>'.join(lines)}</p>"
            data = self._run_fixture("huge-p", body, expect_probes=probes)
            self.assertGreaterEqual(len(data["sheets"]), 3)

        with self.subTest("single-huge-pre"):
            lines = []
            probes = []
            for i in range(1, 251):
                if i in (1, 60, 125, 190, 250):
                    pid = f"pre-{i:03d}"
                    probes.append(pid)
                    lines.append(f'<span data-probe="{pid}">PRE line {i:03d}: monospace block content</span>')
                else:
                    lines.append(f"PRE line {i:03d}: monospace block content")
            body = f"<pre>{chr(10).join(lines)}</pre>"
            data = self._run_fixture("huge-pre", body, expect_probes=probes)
            self.assertGreaterEqual(len(data["sheets"]), 4)

        with self.subTest("oversized-avoid-container"):
            paras = [
                f'<p data-probe="av-{i:02d}" style="min-height: 48px;">Avoid item {i:02d}: forced fallback across multiple pages.</p>'
                for i in range(1, 41)
            ]
            body = f'<div class="avoid-box">{"".join(paras)}</div>'
            probes = [f"av-{i:02d}" for i in range(1, 41)]
            data = self._run_fixture("huge-avoid", body, expect_probes=probes)
            self.assertGreaterEqual(len(data["sheets"]), 3)

        with self.subTest("deeply-nested-containers"):
            paras = [
                f'<p data-probe="dn-{i:02d}">Nested paragraph {i:02d}: testing deep generic flow container recursion.</p>'
                for i in range(1, 81)
            ]
            body = f'<div><div><aside><blockquote>{"".join(paras)}</blockquote></aside></div></div>'
            probes = [f"dn-{i:02d}" for i in range(1, 81)]
            data = self._run_fixture("deep-nested", body, expect_probes=probes)
            self.assertGreaterEqual(len(data["sheets"]), 3)

    def test_pages_structural_boundaries(self):
        with self.subTest("table-100-rows"):
            rows = [
                f'<tr><td>{i:03d}</td><td data-probe="row-{i:03d}">Table row number {i:03d} with sample cell text</td></tr>'
                for i in range(1, 101)
            ]
            body = f'<table><thead><tr><th>#</th><th>Value</th></tr></thead><tbody>{"".join(rows)}</tbody></table>'
            probes = [f"row-{i:03d}" for i in range(1, 101)]
            data = self._run_fixture("table-100", body, expect_probes=probes)
            self.assertGreaterEqual(len(data["sheets"]), 3)

        with self.subTest("nested-lists-oversized-li-and-dl"):
            items = [f'<li data-probe="ul-{i:02d}">Outer list item {i:02d}</li>' for i in range(1, 16)]
            huge_li = '<br>'.join(
                f'<span data-probe="hli-{i:02d}">Oversized LI line {i:02d}</span>' if i in (1, 30, 60) else f"Oversized LI line {i:02d}"
                for i in range(1, 61)
            )
            dl_items = ''.join(
                f'<dt data-probe="dt-{i:02d}">Term {i:02d}</dt><dd data-probe="dd-{i:02d}">Definition text {i:02d}</dd>'
                for i in range(1, 16)
            )
            body = f'<ul>{"".join(items)}<li><ol><li>{huge_li}</li></ol></li></ul><dl>{dl_items}</dl>'
            probes = (
                [f"ul-{i:02d}" for i in range(1, 16)]
                + ["hli-01", "hli-30", "hli-60"]
                + [f"dt-{i:02d}" for i in range(1, 16)]
                + [f"dd-{i:02d}" for i in range(1, 16)]
            )
            self._run_fixture("lists-and-dl", body, expect_probes=probes)

        with self.subTest("forced-hr-page-breaks"):
            body = (
                '<hr class="page-break">'
                '<p style="margin: 0;" data-probe="b1">Section one content.</p>'
                '<hr class="page-break">'
                '<hr class="page-break">'
                '<p style="margin: 0;" data-probe="b2">Section two content.</p>'
                '<section><hr class="page-break"><p style="margin: 0;" data-probe="b3">Section three content.</p></section>'
                '<hr class="page-break">'
            )
            data = self._run_fixture(
                "hr-breaks",
                body,
                allow_forced_break_gaps=True,
                expect_probes=["b1", "b2", "b3"],
                check_min_pages=False,
            )
            self.assertEqual(len(data["sheets"]), 3)
            self.assertEqual(data["probeVisibility"]["b1"][0]["page"], 0)
            self.assertEqual(data["probeVisibility"]["b2"][0]["page"], 1)
            self.assertEqual(data["probeVisibility"]["b3"][0]["page"], 2)

        with self.subTest("small-avoid-box-and-heading-keep-with-next"):
            filler = ''.join(f'<p style="height: 22px; margin: 0 0 10px;" data-probe="f-{i:02d}">Filler {i:02d}</p>' for i in range(1, 25))
            body = (
                filler
                + '<div class="avoid-box" style="height: 150px;" data-probe="small-avoid">Intact avoid box content.</div>'
                + '<h2 data-probe="kept-h">Kept Heading</h2>'
                + '<p data-probe="kept-p">Paragraph that stays with its heading.</p>'
            )
            data = self._run_fixture("keep-with-next", body, expect_probes=["small-avoid", "kept-h", "kept-p"])
            self.assertEqual(
                data["probeVisibility"]["kept-h"][0]["page"],
                data["probeVisibility"]["kept-p"][0]["page"],
            )

    def test_pages_relayout_and_multisheet_word_limits(self):
        paras = [
            f'<p data-probe="w-{i:02d}" style="min-height: 55px; margin: 0 0 18px;">word{i} alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau</p>'
            for i in range(1, 31)
        ]
        body = f'<section data-limit-label="Body" data-limit-exclude="h2" data-word-min="200" data-word-max="400"><h2 data-probe="excl-h">Excluded Heading With Extra Words</h2>{"".join(paras)}</section>'
        probes = ["excl-h"] + [f"w-{i:02d}" for i in range(1, 31)]
        fixture_dir = write_fixture(self.tmp_root, "relayout-limits", body)
        with running_server(fixture_dir) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            turn_pages_on(self.cdp)
            base_data = assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="relayout-base")
            self.assertGreaterEqual(len(base_data["sheets"]), 3)

            # Verify word-count bracket vertically spans across sheets in #__bracket_layer
            bracket_info = self.cdp.eval_json("""(() => {
                const brackets = document.querySelectorAll('#__bracket_layer .__section_wc_bracket');
                if (brackets.length !== 1) return { count: brackets.length };
                const b = brackets[0];
                const badge = b.querySelector('.__section_wc_badge');
                const num = badge.querySelector('.__wc_num').textContent.trim();
                const den = badge.querySelector('.__wc_den').textContent.trim();
                const snap = window.__ld.snapshot();
                const topPx = parseFloat(b.style.top);
                const hPx = parseFloat(b.style.height);
                const lastSheetTopScaled = snap.sheetTops[snap.sheetTops.length - 1] * snap.effectiveScale;
                return {
                    count: 1,
                    over: b.classList.contains('over'),
                    num,
                    den,
                    topPx,
                    botPx: topPx + hPx,
                    lastSheetTopScaled,
                };
            })()""")
            self.assertEqual(bracket_info["count"], 1)
            self.assertTrue(bracket_info["over"])
            self.assertEqual(bracket_info["num"], "600")
            self.assertEqual(bracket_info["den"], "400")
            self.assertGreater(bracket_info["botPx"], bracket_info["lastSheetTopScaled"])

            # Zoom changes preserve logical boundaries AND visibly scale #__zoom_box monotonically in Pages: On
            base_zoom_geom = self.cdp.eval_json("""(() => {
                const zb = document.getElementById('__zoom_box');
                const snap = window.__ld.snapshot();
                return { boxW: zb.getBoundingClientRect().width, scale: snap.effectiveScale };
            })()""")
            for target_zoom in (80, 110, 150, 100):
                wait_render_after(
                    self.cdp,
                    f"""(() => {{
                        const inc = document.querySelector('#__zoom_controls button[data-zoom="in"]');
                        const dec = document.querySelector('#__zoom_controls button[data-zoom="out"]');
                        const rst = document.querySelector('#__zoom_controls button[data-zoom="reset"]');
                        rst.click();
                        const steps = Math.round(({target_zoom} - 100) / 10);
                        for (let i = 0; i < Math.abs(steps); i++) (steps > 0 ? inc : dec).click();
                        return true;
                    }})()""",
                )
                zdata = assert_pagination_integrity(self, self.cdp, expect_probes=probes, label=f"zoom-{target_zoom}")
                self.assertEqual(len(zdata["sheets"]), len(base_data["sheets"]))
                zgeom = self.cdp.eval_json("""(() => {
                    const zb = document.getElementById('__zoom_box');
                    const snap = window.__ld.snapshot();
                    return { boxW: zb.getBoundingClientRect().width, scale: snap.effectiveScale };
                })()""")
                ratio = zgeom["boxW"] / base_zoom_geom["boxW"]
                self.assertAlmostEqual(
                    ratio,
                    target_zoom / 100.0,
                    delta=0.04,
                    msg=f"Pages:On zoom={target_zoom}% did not scale zoom box: {zgeom} vs {base_zoom_geom}",
                )

            # In Pages: Off mode, zooming scales text while keeping visual distance from text edge to paper edge constant
            turn_pages_off(self.cdp)
            if self.cdp.eval_json("window.__ld.snapshot().draftZoom !== 100"):
                wait_render_after(self.cdp, "(document.querySelector('#__zoom_controls button[data-zoom=\"reset\"]').click(), true)")
            off_100 = self.cdp.eval_json("""(() => {
                const doc = window.__ld.getDraftDoc();
                const s = window.__ld.snapshot().effectiveScale;
                const src = doc.getElementById('__ld_source');
                const p = src.querySelector('p');
                const r = doc.createRange();
                r.selectNodeContents(p);
                return {
                    padVisualL: (p.getBoundingClientRect().left - src.getBoundingClientRect().left) * s,
                    lineVisualH: r.getClientRects()[0].height * s,
                };
            })()""")
            wait_render_after(
                self.cdp,
                "(() => { const inc = document.querySelector('#__zoom_controls button[data-zoom=\"in\"]'); inc.click(); inc.click(); inc.click(); return true; })()",
            )
            off_130 = self.cdp.eval_json("""(() => {
                const doc = window.__ld.getDraftDoc();
                const s = window.__ld.snapshot().effectiveScale;
                const src = doc.getElementById('__ld_source');
                const p = src.querySelector('p');
                const r = doc.createRange();
                r.selectNodeContents(p);
                return {
                    padVisualL: (p.getBoundingClientRect().left - src.getBoundingClientRect().left) * s,
                    lineVisualH: r.getClientRects()[0].height * s,
                };
            })()""")
            self.assertGreater(off_130["lineVisualH"], off_100["lineVisualH"] * 1.2, f"Pages:Off text did not grow: {off_100} -> {off_130}")
            self.assertAlmostEqual(off_130["padVisualL"], off_100["padVisualL"], delta=3.0, msg=f"Pages:Off margin bloated: {off_100} -> {off_130}")
            wait_render_after(self.cdp, "(document.querySelector('#__zoom_controls button[data-zoom=\"reset\"]').click(), true)")
            turn_pages_on(self.cdp)

            # Paper change Letter -> A4 via the real combobox UI
            self.cdp.eval_json("""(() => {
                document.getElementById('__page_settings_btn').click();
                const inp = document.getElementById('__ps_paper_input');
                inp.focus();
                inp.click();
                return true;
            })()""")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "document.querySelectorAll('#__ps_paper_list [role=\"option\"]').length > 0"
                ),
                "paper listbox open",
            )
            wait_render_after(
                self.cdp,
                """(() => {
                    const opt = Array.from(document.querySelectorAll('#__ps_paper_list [role="option"]'))
                        .find(o => o.dataset.value === 'a4');
                    if (!opt) throw new Error('A4 option not found');
                    opt.click();
                    return true;
                })()""",
            )
            a4_data = assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="paper-a4")
            self.assertAlmostEqual(a4_data["sheets"][0]["sheetW"], 794, delta=2)
            self.assertAlmostEqual(a4_data["sheets"][0]["sheetH"], 1123, delta=2)

            # Dark mode toggle preserves integrity
            wait_render_after(self.cdp, "(document.getElementById('__mat_dark_btn').click(), true)")
            assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="dark-mode")

            # Pages off/on twice leaves zero duplicated sheets or brackets
            for _ in range(2):
                turn_pages_off(self.cdp)
                turn_pages_on(self.cdp)
            cycle_counts = self.cdp.eval_json("""({
                brackets: document.querySelectorAll('#__bracket_layer .__section_wc_bracket').length,
                sheets: window.__ld.getDraftDoc().querySelectorAll('.ld-sheet').length,
            })""")
            self.assertEqual(cycle_counts["brackets"], 1)
            assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="toggle-roundtrip")

            # Reload preserves Pages: On and integrity
            self.cdp.navigate(f"{url}/?rev=clean")
            wait_ready(self.cdp)
            self.assertTrue(self.cdp.eval_json("window.__ld.snapshot().pagesOn"))
            assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="after-reload")

    def test_print_media_from_pages_mode(self):
        paras = [f'<p data-probe="pr-{i:02d}">Printable paragraph {i:02d}.</p>' for i in range(1, 51)]
        fixture_dir = write_fixture(self.tmp_root, "print-media", f'<section><div class="script-body">{"".join(paras)}</div></section>')
        with running_server(fixture_dir) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            turn_pages_on(self.cdp)
            self.cdp.call("Emulation.setEmulatedMedia", {"media": "print"})
            try:
                shell_vis = self.cdp.eval_json("""({
                    topBarDisp: getComputedStyle(document.getElementById('__top_tabs')).display,
                    zoomDisp: getComputedStyle(document.getElementById('__doc_controls_rail')).display,
                    histDisp: getComputedStyle(document.getElementById('__history_sidebar')).display,
                    commDisp: getComputedStyle(document.getElementById('__comments_sidebar')).display,
                })""")
                self.assertEqual(shell_vis["topBarDisp"], "none")
                self.assertEqual(shell_vis["zoomDisp"], "none")
                self.assertEqual(shell_vis["histDisp"], "none")
                self.assertEqual(shell_vis["commDisp"], "none")

                doc_vis = doc_eval(
                    self.cdp,
                    """({
                        sourceVis: win.getComputedStyle(source).visibility,
                        sheetsDisp: win.getComputedStyle(doc.querySelector('.ld-sheets')).display,
                    })""",
                )
                self.assertEqual(doc_vis["sourceVis"], "visible")
                self.assertEqual(doc_vis["sheetsDisp"], "none")
            finally:
                self.cdp.call("Emulation.setEmulatedMedia", {"media": "screen"})

    def test_pages_boundary_heights_and_metamorphic_invariants(self):
        # US Letter content height with 1in (96px) margin = 1056 - 192 = 864px
        for delta in (-2, -1, 0, 1, 2, 863, 864, 865):
            h = 864 + delta
            with self.subTest(block_height=h):
                body = (
                    f'<div class="avoid-box" style="height:{h}px; margin:0; padding:8px;" data-probe="b-{h}">'
                    f'<p data-probe="bt-{h}">Boundary height {h}px top</p>'
                    "</div>"
                    f'<p data-probe="after-{h}">Trailing paragraph after {h}px block.</p>'
                )
                self._run_fixture(
                    f"boundary-{h}",
                    body,
                    expect_probes=[f"bt-{h}", f"after-{h}"],
                )

        # Metamorphic round-trip: 100 -> 80 -> 100 and Light -> Dark -> Light restore identical sheet slices
        paras = [f'<p data-probe="m-{i:02d}">Metamorphic line {i:02d} checking stable invariants.</p>' for i in range(1, 71)]
        fixture_dir = write_fixture(self.tmp_root, "metamorphic", f'<div class="script-body">{"".join(paras)}</div>')
        with running_server(fixture_dir) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            turn_pages_on(self.cdp)
            base = assert_pagination_integrity(self, self.cdp, label="meta-base")
            assert_text_conservation(self, self.cdp, label="meta-base-cons")

            wait_render_after(
                self.cdp,
                "(document.querySelector('#__zoom_controls button[data-zoom=\"out\"]').click(), document.querySelector('#__zoom_controls button[data-zoom=\"out\"]').click(), true)",
            )
            wait_render_after(self.cdp, "(document.querySelector('#__zoom_controls button[data-zoom=\"reset\"]').click(), true)")
            after_zoom = assert_pagination_integrity(self, self.cdp, label="meta-zoom")
            self.assertEqual(len(after_zoom["sheets"]), len(base["sheets"]))

            for _ in range(3):
                wait_render_after(self.cdp, "(document.getElementById('__mat_dark_btn').click(), true)")
            after_theme = assert_pagination_integrity(self, self.cdp, label="meta-theme")
            self.assertEqual(len(after_theme["sheets"]), len(base["sheets"]))

    def test_generated_documents_property_conservation(self):
        for seed in range(1, 11):
            with self.subTest(seed=seed):
                body, probes, extra_css = generate_document(seed)
                fixture_dir = write_fixture(self.tmp_root, f"gen-{seed}", body, extra_css=extra_css)
                with running_server(fixture_dir) as (url, _port, _proc, _stderr):
                    self.cdp.navigate(f"{url}/?rev=clean")
                    turn_pages_on(self.cdp)
                    assert_pagination_integrity(
                        self,
                        self.cdp,
                        expect_probes=probes,
                        require_exact_one_sheet_for_probes=False,
                        require_fully_visible=False,
                        label=f"gen-{seed}",
                    )
                    assert_text_conservation(self, self.cdp, label=f"gen-{seed}-cons")

    def test_no_blank_pages_at_margin_boundaries(self):
        with self.subTest("exact-margin-boundary"):
            for offset in (-3, -2, -1, 0):
                spacer_h = 864 + offset - 24
                body = (
                    f'<p style="height: 24px; line-height: 24px; margin: 0;" data-probe="lead">Lead line {offset}.</p>'
                    f'<div style="height: {spacer_h}px; margin: 0 0 12px; display: flex; align-items: flex-end;" data-probe="sp">'
                    f'<p style="margin: 0;">Spacer bottom line {offset}.</p></div>'
                    + "".join(
                        f'<p style="margin: 0 0 12px;" data-probe="after-{i}">Synthetic boundary paragraph {i} with plain test text.</p>'
                        for i in range(1, 22)
                    )
                )
                fixture_dir = write_fixture(self.tmp_root, f"margin-bnd-{offset}", body)
                with running_server(fixture_dir) as (url, _port, _proc, _stderr):
                    self.cdp.navigate(f"{url}/?rev=clean")
                    turn_pages_on(self.cdp)
                    assert_pagination_integrity(
                        self,
                        self.cdp,
                        expect_probes=["lead", "after-1", "after-21"],
                        require_exact_one_sheet_for_probes=False,
                        require_fully_visible=False,
                        label=f"margin-bnd-{offset}",
                    )
                    assert_text_conservation(self, self.cdp, label=f"margin-bnd-{offset}-cons")

        with self.subTest("script-layout-settings-sweep"):
            speeches = []
            for i in range(1, 91):
                if i in (22, 61):
                    speeches.append(
                        f'<div class="speech speech-annotated" data-probe="ann-{i}">'
                        f'<div class="speech-lines">SPEAKER {i}<br>Synthetic verse line one for layout testing.<br>Synthetic verse line two for layout testing.</div>'
                        f'<aside class="scan-box">Note:<br>stress pattern check line<br>(11 syllables, example)</aside>'
                        f'</div>'
                    )
                else:
                    speeches.append(
                        f'<p class="speech" data-probe="sp-{i}">SPEAKER {i}<br>'
                        f'Synthetic dialogue line alpha beta gamma delta.<br>'
                        f'Synthetic dialogue line epsilon zeta eta theta.</p>'
                    )
            extra_css = (
                ".script-body { margin-top: 8px; }"
                ".speech { margin: 0.45rem 0; line-height: 1.42; }"
                ".speech-annotated { display: grid; grid-template-columns: minmax(0, 1fr) 240px; gap: 1rem; align-items: center; break-inside: avoid; page-break-inside: avoid; }"
                ".scan-box { border: 1px solid #d1d5db; padding: 0.5rem 0.75rem; font-size: 10.5pt; line-height: 1.4; }"
            )
            body = f'<div class="script-body">{"".join(speeches)}</div>'
            fixture_dir = write_fixture(self.tmp_root, "script-sweep", body, extra_css=extra_css)
            with running_server(fixture_dir) as (url, _port, _proc, _stderr):
                self.cdp.navigate(f"{url}/?rev=clean")
                wait_ready(self.cdp)
                combos = [
                    ("11", "0.85"),
                    ("12", "0.85"),
                    ("13", "0.85"),
                    ("12", "0.5"),
                    ("12", "1.0"),
                    ("11", "0.5"),
                ]
                for size_val, margin_val in combos:
                    turn_pages_off(self.cdp)
                    wait_render_after(
                        self.cdp,
                        f"""(() => {{
                            const sz = document.getElementById('__ps_size');
                            const mg = document.getElementById('__ps_margin');
                            sz.value = {size_val!r};
                            sz.dispatchEvent(new Event('input', {{bubbles: true}}));
                            mg.value = {margin_val!r};
                            mg.dispatchEvent(new Event('input', {{bubbles: true}}));
                            return true;
                        }})()""",
                    )
                    turn_pages_on(self.cdp)
                    assert_pagination_integrity(
                        self,
                        self.cdp,
                        expect_probes=["sp-1", "ann-22", "ann-61", "sp-90"],
                        require_exact_one_sheet_for_probes=False,
                        require_fully_visible=False,
                        label=f"script-{size_val}-{margin_val}",
                    )

        with self.subTest("pure-slicer-and-mapper-invariants"):
            fixture_dir = write_fixture(self.tmp_root, "slicer-fuzz", "<p>Stub.</p>")
            with running_server(fixture_dir) as (url, _port, _proc, _stderr):
                self.cdp.navigate(f"{url}/?rev=clean")
                wait_ready(self.cdp)
                errors = self.cdp.eval_json(r"""(() => {
                    const fn = window.__ld.computePageSlices;
                    const mapY = window.__ld.mapDocYToSheetY;
                    const invY = window.__ld.sheetYToDocY;
                    const errs = [];

                    // 1. Empty doc & spacer-only docs emit []
                    if (fn([], 864, 0).length !== 0) errs.push('empty doc should return []');
                    if (fn([{ top: 0, bottom: 100, hasContent: false }], 864, 100).length !== 0) errs.push('spacer-only should return []');
                    if (fn([{ forcedBreak: true, top: 10, bottom: 10 }], 864, 100).length !== 0) errs.push('forced-break-only should return []');

                    // 2. Two consecutive full-height blocks with 12px gap => EXACTLY 2 pages (gap discarded!)
                    const twoFull = fn([
                        { top: 0, bottom: 864, hasContent: true },
                        { top: 876, bottom: 1740, hasContent: true },
                    ], 864, 1740);
                    if (twoFull.length !== 2 || twoFull[0].startY !== 0 || twoFull[0].endY !== 864 || twoFull[1].startY !== 876 || twoFull[1].endY !== 1740) {
                        errs.push('two-full-height failed: ' + JSON.stringify(twoFull));
                    }

                    // 3. Half-open boundary affinity & discarded gap snapping in mapDocYToSheetY + inverse
                    const tops = [16, 1096];
                    const pad = 96;
                    const boundarySlices = [{ startY: 0, endY: 864 }, { startY: 864, endY: 1728 }];
                    if (mapY(864, boundarySlices, tops, pad, 'start') !== 1096 + pad) errs.push('boundary start affinity failed');
                    if (mapY(864, boundarySlices, tops, pad, 'end') !== 16 + pad + 864) errs.push('boundary end affinity failed');
                    if (mapY(870, twoFull, tops, pad, 'start') !== 1096 + pad) errs.push('gap start snap failed');
                    if (mapY(870, twoFull, tops, pad, 'end') !== 16 + pad + 864) errs.push('gap end snap failed');
                    if (Math.abs(invY(1096 + pad + 120, twoFull, tops, pad) - (876 + 120)) > 0.1) errs.push('inverse sheetYToDocY failed');
                    if (mapY(450, [], [], 0, 'start') !== 450) errs.push('empty slices identity failed');

                    // 4. Widow/orphan explicit check on 4-line paragraph near page bottom
                    const wo = fn([
                        { top: 0, bottom: 365, hasContent: true },
                        { top: 375, bottom: 395, hasContent: true, groupId: 2, lineIndex: 0, groupLen: 4 },
                        { top: 397, bottom: 417, hasContent: true, groupId: 2, lineIndex: 1, groupLen: 4 },
                        { top: 419, bottom: 439, hasContent: true, groupId: 2, lineIndex: 2, groupLen: 4 },
                        { top: 441, bottom: 461, hasContent: true, groupId: 2, lineIndex: 3, groupLen: 4 },
                    ], 400, 461);
                    if (wo.length !== 2 || wo[0].endY > 370 || wo[1].startY !== 375) {
                        errs.push('orphan line was not pulled to next page: ' + JSON.stringify(wo));
                    }

                    function check(name, atoms, cap, docH) {
                        const slices = fn(atoms, cap, docH);
                        if (!slices.length) { errs.push(name + ': empty slices'); return; }
                        for (let i = 0; i < slices.length; i++) {
                            const s = slices[i];
                            const h = s.endY - s.startY;
                            if (h > cap + 0.5) errs.push(name + ': slice ' + i + ' exceeds cap (' + h.toFixed(2) + ' > ' + cap + ')');
                            if (h <= 0.5) errs.push(name + ': slice ' + i + ' non-positive (' + h.toFixed(2) + ')');
                            if (i > 0 && s.startY < slices[i - 1].endY - 0.01) errs.push(name + ': overlap at slice ' + i);
                        }
                        for (const a of atoms) {
                            if (a.forcedBreak || a.hasContent === false) continue;
                            // Full vertical interval covered (not just midpoint)
                            const probes = [a.top + 0.5, (a.top + a.bottom) / 2, a.bottom - 0.5];
                            for (const y of probes) {
                                const clamped = Math.max(0, Math.min(docH - 0.1, y));
                                const covered = slices.some((s) => clamped >= s.startY - 0.5 && clamped <= s.endY + 0.5);
                                if (!covered) {
                                    errs.push(name + ': uncovered atom y=' + y + ' in [' + a.top + ',' + a.bottom + ']');
                                    break;
                                }
                            }
                        }
                    }

                    // 5. Sweep margin gaps 0..15px right around cap boundary
                    const cap = 500;
                    for (let gap = 0; gap <= 15; gap++) {
                        for (let endOff = -4; endOff <= 1; endOff++) {
                            const b1 = cap + endOff;
                            const atoms = [
                                { forcedBreak: false, top: 0, bottom: b1, keepWithNext: false, groupId: 1, lineIndex: 0, groupLen: 1 },
                                { forcedBreak: false, top: b1 + gap, bottom: b1 + gap + 60, keepWithNext: false, groupId: 2, lineIndex: 0, groupLen: 1 },
                                { forcedBreak: false, top: b1 + gap + 72, bottom: b1 + gap + 132, keepWithNext: false, groupId: 3, lineIndex: 0, groupLen: 1 },
                            ];
                            check('gap-' + gap + '-off-' + endOff, atoms, cap, b1 + gap + 132);
                        }
                    }

                    // 6. Leading/consecutive/trailing forced breaks
                    check('forced-breaks', [
                        { forcedBreak: true, top: 0, bottom: 2 },
                        { forcedBreak: false, top: 10, bottom: 80 },
                        { forcedBreak: true, top: 90, bottom: 92 },
                        { forcedBreak: true, top: 95, bottom: 97 },
                        { forcedBreak: false, top: 105, bottom: 180 },
                        { forcedBreak: true, top: 190, bottom: 192 },
                    ], 400, 200);

                    // 7. Oversized single block
                    check('oversized', [
                        { forcedBreak: false, top: 0, bottom: 1250 },
                        { forcedBreak: false, top: 1262, bottom: 1320 },
                    ], 400, 1320);

                    // 8. keepWithNext chain at boundary
                    check('kwn-chain', [
                        { forcedBreak: false, top: 0, bottom: 350 },
                        { forcedBreak: false, top: 360, bottom: 390, keepWithNext: true },
                        { forcedBreak: false, top: 398, bottom: 425 },
                    ], 400, 425);

                    return errs;
                })()""")
                self.assertEqual(errors, [], f"pure slicer fuzz failures: {errors[:10]}")


if __name__ == "__main__":
    unittest.main()
