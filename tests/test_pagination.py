"""Pagination / Pages-mode regression suite for live-doc-server."""

import shutil
import tempfile
import unittest
from pathlib import Path

from support.cdp import CDPClient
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


def turn_pages_on(cdp: CDPClient):
    is_on = cdp.eval_json("document.body.classList.contains('__show_page_breaks')")
    if not is_on:
        cdp.eval_json("(document.getElementById('__page_breaks_btn').click(), true)")
    cdp.wait_until(
        lambda: cdp.eval_json(
            "document.body.classList.contains('__paged_active') "
            "&& document.querySelectorAll('#__paged_view .__page_sheet').length >= 1"
        ),
        "Pages: On activation",
    )
    cdp.wait_layout_stable()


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
            filler = ''.join(f'<p style="height: 22px; margin: 0 0 10px;" data-probe="f-{i:02d}">Filler {i:02d}</p>' for i in range(1, 26))
            # Total ~800px so avoid-box + heading fall right across page 1 bottom (letter content ~912px)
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
        # ~310 words excluded heading -> inside [200, 400] limit, spanning >= 3 sheets via vertical spacing
        paras = [
            f'<p data-probe="w-{i:02d}" style="min-height: 55px; margin: 0 0 18px;">word{i} alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau</p>'
            for i in range(1, 31)
        ]
        # 30 * 20 = 600 words -> over 400 max
        body = f'<section data-limit-label="Body" data-limit-exclude="h2" data-word-min="200" data-word-max="400"><h2 data-probe="excl-h">Excluded Heading With Extra Words</h2>{"".join(paras)}</section>'
        probes = ["excl-h"] + [f"w-{i:02d}" for i in range(1, 31)]
        fixture_dir = write_fixture(self.tmp_root, "relayout-limits", body)
        with running_server(fixture_dir) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            turn_pages_on(self.cdp)
            base_data = assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="relayout-base")
            self.assertGreaterEqual(len(base_data["sheets"]), 3)

            # Verify word-count bracket vertically spans from first counted child to last counted child across sheets
            bracket_info = self.cdp.eval_json("""(() => {
                const brackets = document.querySelectorAll('#__paged_view .__section_wc_bracket');
                if (brackets.length !== 1) return { count: brackets.length };
                const b = brackets[0];
                const badge = b.querySelector('.__section_wc_badge');
                const num = badge.querySelector('.__wc_num').textContent.trim();
                const den = badge.querySelector('.__wc_den').textContent.trim();
                const sheets = Array.from(document.querySelectorAll('#__paged_view .__page_sheet'));
                const topPx = parseFloat(b.style.top);
                const hPx = parseFloat(b.style.height);
                const lastSheetTop = sheets[sheets.length - 1].offsetTop;
                return {
                    count: 1,
                    over: b.classList.contains('over'),
                    num,
                    den,
                    topPx,
                    botPx: topPx + hPx,
                    lastSheetTop,
                };
            })()""")
            self.assertEqual(bracket_info["count"], 1)
            self.assertTrue(bracket_info["over"])
            self.assertEqual(bracket_info["num"], "600")  # Excluded heading not counted
            self.assertEqual(bracket_info["den"], "400")
            self.assertGreater(bracket_info["botPx"], bracket_info["lastSheetTop"])

            # Zoom changes preserve logical boundaries AND visibly scale rendered geometry in Pages: On
            base_zoom_geom = self.cdp.eval_json("""(() => {
                const sh = document.querySelector('#__paged_view .__page_sheet');
                const p = document.querySelector('#__paged_view .__page_clone p');
                const r = document.createRange();
                r.selectNodeContents(p);
                return {
                    sheetW: sh.getBoundingClientRect().width,
                    lineH: r.getClientRects()[0].height,
                };
            })()""")
            for target_zoom in (80, 110, 150, 100):
                self.cdp.eval_json(f"""(() => {{
                    const lbl = document.getElementById('__zoom_label');
                    const inc = document.querySelector('#__zoom_controls button[data-zoom="in"]');
                    const dec = document.querySelector('#__zoom_controls button[data-zoom="out"]');
                    const rst = document.querySelector('#__zoom_controls button[data-zoom="reset"]');
                    rst.click();
                    const cur = 100;
                    const steps = Math.round(({target_zoom} - cur) / 10);
                    for (let i = 0; i < Math.abs(steps); i++) (steps > 0 ? inc : dec).click();
                    return lbl.textContent;
                }})()""")
                self.cdp.wait_layout_stable()
                zdata = assert_pagination_integrity(self, self.cdp, expect_probes=probes, label=f"zoom-{target_zoom}")
                self.assertEqual(len(zdata["sheets"]), len(base_data["sheets"]))
                zgeom = self.cdp.eval_json("""(() => {
                    const sh = document.querySelector('#__paged_view .__page_sheet');
                    const p = document.querySelector('#__paged_view .__page_clone p');
                    const r = document.createRange();
                    r.selectNodeContents(p);
                    return {
                        sheetW: sh.getBoundingClientRect().width,
                        lineH: r.getClientRects()[0].height,
                    };
                })()""")
                ratio = zgeom["sheetW"] / base_zoom_geom["sheetW"]
                expected_ratio = target_zoom / 100.0
                self.assertAlmostEqual(
                    ratio,
                    expected_ratio,
                    delta=0.06,
                    msg=f"Pages:On zoom={target_zoom}% did not scale sheet width: {zgeom} vs {base_zoom_geom}",
                )
                if target_zoom == 150:
                    self.assertGreater(zgeom["lineH"], base_zoom_geom["lineH"] * 1.35)
                elif target_zoom == 110:
                    self.assertGreater(zgeom["lineH"], base_zoom_geom["lineH"] * 1.05)

            # In Pages: Off mode, zooming scales text while keeping horizontal padding visually constant
            self.cdp.eval_json("(document.getElementById('__page_breaks_btn').click(), true)")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("!document.body.classList.contains('__paged_active')"),
                "Pages off for zoom margin check",
            )
            self.cdp.wait_layout_stable()
            off_100 = self.cdp.eval_json("""(() => {
                document.querySelector('#__zoom_controls button[data-zoom="reset"]').click();
                const m = document.querySelector('body > main.document');
                const p = m.querySelector('p');
                const r = document.createRange();
                r.selectNodeContents(p);
                return {
                    padL: p.getBoundingClientRect().left - m.getBoundingClientRect().left,
                    lineH: r.getClientRects()[0].height,
                };
            })()""")
            self.cdp.eval_json("""(() => {
                const inc = document.querySelector('#__zoom_controls button[data-zoom="in"]');
                inc.click(); inc.click(); inc.click();
                return true;
            })()""")
            self.cdp.wait_layout_stable()
            off_130 = self.cdp.eval_json("""(() => {
                const m = document.querySelector('body > main.document');
                const p = m.querySelector('p');
                const r = document.createRange();
                r.selectNodeContents(p);
                return {
                    padL: p.getBoundingClientRect().left - m.getBoundingClientRect().left,
                    lineH: r.getClientRects()[0].height,
                };
            })()""")
            self.assertGreater(off_130["lineH"], off_100["lineH"] * 1.15, f"Pages:Off text did not grow: {off_100} -> {off_130}")
            self.assertAlmostEqual(off_130["padL"], off_100["padL"], delta=4.0, msg=f"Pages:Off margin bloated: {off_100} -> {off_130}")
            self.cdp.eval_json("(document.querySelector('#__zoom_controls button[data-zoom=\"reset\"]').click(), true)")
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
            self.cdp.eval_json("""(() => {
                const opt = Array.from(document.querySelectorAll('#__ps_paper_list [role="option"]'))
                    .find(o => o.textContent.toLowerCase().includes('a4'));
                if (!opt) throw new Error('A4 option not found');
                opt.click();
                return true;
            })()""")
            self.cdp.wait_layout_stable()
            a4_data = assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="paper-a4")
            self.assertAlmostEqual(a4_data["sheets"][0]["sheetW"], 794, delta=2)
            self.assertAlmostEqual(a4_data["sheets"][0]["sheetH"], 1123, delta=2)

            # Dark mode toggle preserves integrity
            self.cdp.eval_json("(document.getElementById('__mat_dark_btn').click(), true)")
            self.cdp.wait_layout_stable()
            assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="dark-mode")

            # Pages off/on twice leaves zero duplicated sheets or brackets
            for cycle in range(2):
                self.cdp.eval_json("(document.getElementById('__page_breaks_btn').click(), true)")
                self.cdp.wait_until(
                    lambda: self.cdp.eval_json("!document.body.classList.contains('__paged_active')"),
                    f"Pages off cycle {cycle}",
                )
                self.cdp.eval_json("(document.getElementById('__page_breaks_btn').click(), true)")
                self.cdp.wait_until(
                    lambda: self.cdp.eval_json("document.body.classList.contains('__paged_active')"),
                    f"Pages on cycle {cycle}",
                )
                self.cdp.wait_layout_stable()
            cycle_counts = self.cdp.eval_json("""({
                brackets: document.querySelectorAll('#__paged_view .__section_wc_bracket').length,
                sheets: document.querySelectorAll('#__paged_view .__page_sheet').length,
            })""")
            self.assertEqual(cycle_counts["brackets"], 1)
            assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="toggle-roundtrip")

            # Reload preserves Pages: On and integrity
            self.cdp.navigate(f"{url}/?rev=clean")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.body.classList.contains('__paged_active')"),
                "Pages restored after reload",
            )
            assert_pagination_integrity(self, self.cdp, expect_probes=probes, label="after-reload")

    def test_print_media_from_pages_mode(self):
        paras = [f'<p data-probe="pr-{i:02d}">Printable paragraph {i:02d}.</p>' for i in range(1, 51)]
        fixture_dir = write_fixture(self.tmp_root, "print-media", f'<section><div class="script-body">{"".join(paras)}</div></section>')
        with running_server(fixture_dir) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            turn_pages_on(self.cdp)
            self.cdp.call("Emulation.setEmulatedMedia", {"media": "print"})
            try:
                vis = self.cdp.eval_json("""({
                    mainDisp: getComputedStyle(document.querySelector('body > main.document')).display,
                    pvDisp: getComputedStyle(document.getElementById('__paged_view')).display,
                    topBarDisp: getComputedStyle(document.getElementById('__top_tabs')).display,
                    zoomDisp: getComputedStyle(document.getElementById('__zoom_controls')).display,
                })""")
                self.assertNotEqual(vis["mainDisp"], "none")
                self.assertEqual(vis["pvDisp"], "none")
                self.assertEqual(vis["topBarDisp"], "none")
                self.assertEqual(vis["zoomDisp"], "none")
            finally:
                self.cdp.call("Emulation.setEmulatedMedia", {"media": "screen"})

    def test_pages_boundary_heights_and_metamorphic_invariants(self):
        # US Letter content height with 72px padding = 1056 - 144 = 912px
        for delta in (-2, -1, 0, 1, 2, 911, 912, 913):
            h = 912 + delta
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

            # Zoom 100 -> 80 -> 100
            self.cdp.eval_json("(document.querySelector('#__zoom_controls button[data-zoom=\"out\"]').click(), document.querySelector('#__zoom_controls button[data-zoom=\"out\"]').click(), true)")
            self.cdp.wait_layout_stable()
            self.cdp.eval_json("(document.querySelector('#__zoom_controls button[data-zoom=\"reset\"]').click(), true)")
            self.cdp.wait_layout_stable()
            after_zoom = assert_pagination_integrity(self, self.cdp, label="meta-zoom")
            self.assertEqual(len(after_zoom["sheets"]), len(base["sheets"]))

            # Theme cycle back to start (3 clicks)
            for _ in range(3):
                self.cdp.eval_json("(document.getElementById('__mat_dark_btn').click(), true)")
            self.cdp.wait_layout_stable()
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
            # Letter paper (1056px) minus default 1in (96px) top & bottom margins => PAGE_CONTENT_H = 864px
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
                self.cdp.wait_until(lambda: self.cdp.eval_json("!!document.getElementById('__page_breaks_btn')"), "ready", timeout=10)
                combos = [
                    ("11", "0.85"),
                    ("12", "0.85"),
                    ("13", "0.85"),
                    ("12", "0.5"),
                    ("12", "1.0"),
                    ("11", "0.5"),
                ]
                for size_val, margin_val in combos:
                    self.cdp.eval_json(
                        f"""(() => {{
                            if (document.body.classList.contains('__show_page_breaks')) {{
                                document.getElementById('__page_breaks_btn').click();
                            }}
                            const sz = document.getElementById('__ps_size');
                            const mg = document.getElementById('__ps_margin');
                            sz.value = {size_val!r};
                            sz.dispatchEvent(new Event('input', {{bubbles: true}}));
                            sz.dispatchEvent(new Event('change', {{bubbles: true}}));
                            mg.value = {margin_val!r};
                            mg.dispatchEvent(new Event('input', {{bubbles: true}}));
                            mg.dispatchEvent(new Event('change', {{bubbles: true}}));
                            return true;
                        }})()"""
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

        with self.subTest("pure-slicer-fuzz"):
            fixture_dir = write_fixture(self.tmp_root, "slicer-fuzz", "<p>Stub.</p>")
            with running_server(fixture_dir) as (url, _port, _proc, _stderr):
                self.cdp.navigate(f"{url}/?rev=clean")
                self.cdp.wait_until(lambda: self.cdp.eval_json("typeof window.__liveDocComputePageSlices === 'function'"), "slicer exposed", timeout=10)
                errors = self.cdp.eval_json(r"""(() => {
                    const fn = window.__liveDocComputePageSlices;
                    const errs = [];
                    function check(name, atoms, cap, docH) {
                        const slices = fn(atoms, cap, docH);
                        if (!slices.length) { errs.push(name + ': empty slices'); return; }
                        for (let i = 0; i < slices.length; i++) {
                            const s = slices[i];
                            const h = s.endY - s.startY;
                            if (h > cap + 0.5) errs.push(name + ': slice ' + i + ' exceeds cap (' + h.toFixed(2) + ' > ' + cap + ')');
                            if (h <= 0.5) errs.push(name + ': slice ' + i + ' non-positive (' + h.toFixed(2) + ')');
                        }
                        for (const a of atoms) {
                            if (a.forcedBreak) continue;
                            const mid = Math.max(0, Math.min(docH - 0.1, (a.top + a.bottom) / 2));
                            const covered = slices.some((s) => mid >= s.startY - 0.5 && mid <= s.endY + 0.5);
                            if (!covered) errs.push(name + ': uncovered atom [' + a.top + ',' + a.bottom + ']');
                        }
                    }

                    // Sweep margin gaps 0..15px right around cap boundary
                    const cap = 500;
                    for (let gap = 0; gap <= 15; gap++) {
                        for (let endOff = -4; endOff <= 1; endOff++) {
                            const b1 = cap + endOff;
                            const atoms = [
                                { forcedBreak: false, top: 0, bottom: b1, keepWithNext: false, groupId: 1, lineIdx: 0, groupLen: 1 },
                                { forcedBreak: false, top: b1 + gap, bottom: b1 + gap + 60, keepWithNext: false, groupId: 2, lineIdx: 0, groupLen: 1 },
                                { forcedBreak: false, top: b1 + gap + 72, bottom: b1 + gap + 132, keepWithNext: false, groupId: 3, lineIdx: 0, groupLen: 1 },
                            ];
                            check('gap-' + gap + '-off-' + endOff, atoms, cap, b1 + gap + 132);
                        }
                    }

                    // Leading/consecutive/trailing forced breaks
                    check('forced-breaks', [
                        { forcedBreak: true, top: 0, bottom: 2 },
                        { forcedBreak: false, top: 10, bottom: 80, keepWithNext: false, groupId: 1, lineIdx: 0, groupLen: 1 },
                        { forcedBreak: true, top: 90, bottom: 92 },
                        { forcedBreak: true, top: 95, bottom: 97 },
                        { forcedBreak: false, top: 105, bottom: 180, keepWithNext: false, groupId: 2, lineIdx: 0, groupLen: 1 },
                        { forcedBreak: true, top: 190, bottom: 192 },
                    ], 400, 200);

                    // Oversized single block
                    check('oversized', [
                        { forcedBreak: false, top: 0, bottom: 1250, keepWithNext: false, groupId: 1, lineIdx: 0, groupLen: 1 },
                        { forcedBreak: false, top: 1262, bottom: 1320, keepWithNext: false, groupId: 2, lineIdx: 0, groupLen: 1 },
                    ], 400, 1320);

                    // keepWithNext chain at boundary
                    check('kwn-chain', [
                        { forcedBreak: false, top: 0, bottom: 350, keepWithNext: false, groupId: 1, lineIdx: 0, groupLen: 1 },
                        { forcedBreak: false, top: 360, bottom: 390, keepWithNext: true, groupId: 2, lineIdx: 0, groupLen: 1 },
                        { forcedBreak: false, top: 398, bottom: 425, keepWithNext: false, groupId: 3, lineIdx: 0, groupLen: 1 },
                    ], 400, 425);

                    // 4-line widow/orphan group
                    check('widow-orphan', [
                        { forcedBreak: false, top: 0, bottom: 365, keepWithNext: false, groupId: 1, lineIdx: 0, groupLen: 1 },
                        { forcedBreak: false, top: 375, bottom: 395, keepWithNext: false, groupId: 2, lineIdx: 0, groupLen: 4 },
                        { forcedBreak: false, top: 397, bottom: 417, keepWithNext: false, groupId: 2, lineIdx: 1, groupLen: 4 },
                        { forcedBreak: false, top: 419, bottom: 439, keepWithNext: false, groupId: 2, lineIdx: 2, groupLen: 4 },
                        { forcedBreak: false, top: 441, bottom: 461, keepWithNext: false, groupId: 2, lineIdx: 3, groupLen: 4 },
                    ], 400, 461);

                    return errs;
                })()""")
                self.assertEqual(errors, [], f"pure slicer fuzz failures: {errors[:10]}")


if __name__ == "__main__":
    unittest.main()
