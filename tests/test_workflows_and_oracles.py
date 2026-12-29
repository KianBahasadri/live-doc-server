"""Real-input browser workflow, oracle, breakpoint, geometry-neutral highlight, and no-reload tests."""

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from support.cdp import CDPClient
from support.doc import (
    doc_eval,
    drag_select_in_draft,
    turn_pages_off,
    turn_pages_on,
    wait_ready,
    wait_render_after,
)
from support.server import find_chrome, running_server


SHELL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Workflow Fixture</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: Georgia, serif; font-size: 12pt; line-height: 1.5; }}
    main.document {{ max-width: 820px; margin: 0 auto; background: #fff; color: #111; padding: 72px; }}
    p {{ margin: 0 0 14px; }}
  </style>
</head>
<body>
  <main class="document">
    {body}
  </main>
</body>
</html>
"""


class TestWorkflowsAndOracles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chrome_bin = find_chrome()
        if not cls.chrome_bin:
            raise unittest.SkipTest("Chromium/Chrome not found")
        cls.tmp_root = Path(tempfile.mkdtemp(prefix="live-doc-workflows-"))
        cls.cdp = CDPClient(cls.chrome_bin, 1440, 900)
        cls.cdp.__enter__()

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "cdp", None):
            cls.cdp.__exit__(None, None, None)
        if getattr(cls, "tmp_root", None):
            shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def _make_project(self, name: str, body: str, comments: list | None = None, materials: dict | None = None) -> Path:
        d = self.tmp_root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(SHELL.format(body=body), encoding="utf-8")
        (d / "comments.json").write_text(json.dumps(comments or []), encoding="utf-8")
        if materials:
            md = d / "materials"
            md.mkdir(exist_ok=True)
            tabs = []
            for idx, (fname, content) in enumerate(materials.items()):
                fp = md / fname
                if isinstance(content, bytes):
                    fp.write_bytes(content)
                else:
                    fp.write_text(content, encoding="utf-8")
                tabs.append({"id": f"m{idx}", "title": fname, "file": fname})
            (md / "tabs.json").write_text(json.dumps(tabs), encoding="utf-8")
        return d

    def test_comments_workflow_and_scroll_in_pages_mode(self):
        paras = [
            f'<p data-idx="{i}">Paragraph {i:02d}: unique sample sentence number {i:02d} for real mouse selection.</p>'
            for i in range(1, 71)
        ]
        proj = self._make_project("comments-pages", "".join(paras))
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.clear_errors()
            self.cdp.navigate(f"{url}/?rev=clean")
            turn_pages_on(self.cdp)
            self.assertGreaterEqual(self.cdp.eval_json("window.__ld.snapshot().sliceCount"), 3)

            # Find a visible paragraph on the final sheet inside iframe#__draft_frame
            sel_info = doc_eval(
                self.cdp,
                """(() => {
                    const sheets = doc.querySelectorAll('.ld-sheet');
                    const last = sheets[sheets.length - 1];
                    const vr = last.querySelector('.ld-sheet-viewport').getBoundingClientRect();
                    const ps = Array.from(last.querySelectorAll('.ld-sheet-clone p[data-idx]'));
                    const target = ps.find(p => {
                        const r = p.getBoundingClientRect();
                        return r.top >= vr.top - 1 && r.bottom <= vr.bottom + 1 && p.textContent.includes('Paragraph 68');
                    }) || ps.reverse().find(p => {
                        const r = p.getBoundingClientRect();
                        return r.top >= vr.top - 1 && r.bottom <= vr.bottom + 1;
                    });
                    if (!target) return { error: 'no visible target on last sheet' };
                    return { idx: target.getAttribute('data-idx'), text: target.textContent.trim() };
                })()""",
            )
            self.assertNotIn("error", sel_info, sel_info)

            target_sel = f'.ld-sheet:last-of-type .ld-sheet-clone p[data-idx="{sel_info["idx"]}"]'
            drag_select_in_draft(self.cdp, target_sel)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("getComputedStyle(document.getElementById('__selection_comment_btn')).display !== 'none'"),
                "floating comment button visible in Pages mode",
            )
            self.cdp.wait_layout_stable()
            self.cdp.click_element("#__selection_comment_btn")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("!document.getElementById('__new_comment_box').hidden"),
                "comment composer open",
            )
            self.cdp.insert_text("Pages mode comment works!")
            self.cdp.press_key("Enter", code="Enter", modifiers=2, windows_vk=13)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__comments_list').textContent.includes('Pages mode comment works!')"),
                "comment posted in sidebar",
            )

            # Reload, jump back to top of #__doc_scroll, click sidebar comment -> scrolls sheet into view and activates highlight!
            self.cdp.navigate(f"{url}/?rev=clean")
            wait_ready(self.cdp)
            self.assertTrue(self.cdp.eval_json("window.__ld.snapshot().pagesOn"))
            self.cdp.eval_json("(document.getElementById('__doc_scroll').scrollTop = 0, true)")
            self.cdp.wait_layout_stable()
            self.cdp.click_element("#__comments_list .c-card")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const scrollEl = document.getElementById('__doc_scroll');
                    const doc = window.__ld.getDraftDoc();
                    const hl = doc && doc.defaultView && doc.defaultView.CSS.highlights.get('ld-comment-active');
                    return scrollEl.scrollTop > 400 && Boolean(hl && hl.size > 0);
                })()"""),
                "active comment scrolled into view and registered ld-comment-active highlight",
                timeout=6.0,
            )
            self.assertEqual(self.cdp.exceptions, [])

    def test_no_reload_comment_crud_preserves_instance_id(self):
        proj = self._make_project("no-reload-crud", '<p id="target">Keep this page instance alive during comment edits.</p>')
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.clear_errors()
            self.cdp.navigate(f"{url}/?rev=clean")
            wait_ready(self.cdp)
            inst_before = self.cdp.eval_json("window.__ldInstanceId")
            self.assertTrue(inst_before)

            drag_select_in_draft(self.cdp, "#target")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("getComputedStyle(document.getElementById('__selection_comment_btn')).display !== 'none'"),
                "selection button visible",
            )
            self.cdp.wait_layout_stable()
            self.cdp.click_element("#__selection_comment_btn")
            self.cdp.insert_text("Zero reload comment")
            self.cdp.press_key("Enter", code="Enter", modifiers=2, windows_vk=13)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__comments_list').textContent.includes('Zero reload comment')"),
                "comment rendered",
            )
            self.assertEqual(self.cdp.eval_json("window.__ldInstanceId"), inst_before)

            # Resolve -> Reopen -> Delete without reloading shell!
            self.cdp.click_element('#__comments_list button[data-action="resolve"]')
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__comments_count').textContent.trim() === '0 / 1'"),
                "comment resolved without reload",
            )
            self.assertEqual(self.cdp.eval_json("window.__ldInstanceId"), inst_before)

            self.cdp.click_element('#__comments_filters button[data-filter="all"]')
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.querySelectorAll('#__comments_list .c-card').length === 1"),
                "all filter shows resolved card",
            )
            self.cdp.click_element('#__comments_list button[data-action="delete"]')
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__confirm_delete_dialog').open"),
                "delete dialog open",
            )
            self.cdp.click_element("#__confirm_delete_btn")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__comments_count').textContent.trim() === '0 / 0'"),
                "comment deleted without reload",
            )
            self.assertEqual(self.cdp.eval_json("window.__ldInstanceId"), inst_before)
            self.assertEqual(self.cdp.exceptions, [])

    def test_comment_highlights_are_geometry_neutral(self):
        long_p = " ".join(f"word{i}" for i in range(1, 80))
        proj = self._make_project("geom-neutral", f'<p id="p1">{long_p}</p><p id="p2">Following paragraph stays fixed.</p>')
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            wait_ready(self.cdp)
            turn_pages_off(self.cdp)

            measure_js = """(() => {
                const p1 = source.querySelector('#p1');
                const p2 = source.querySelector('#p2');
                const r = doc.createRange();
                r.selectNodeContents(p1);
                const lines = Array.from(r.getClientRects()).map(x => [x.left, x.top, x.width, x.height]);
                const p2r = p2.getBoundingClientRect();
                return { lines, p2Top: p2r.top, markTags: source.querySelectorAll('mark').length };
            })()"""
            before = doc_eval(self.cdp, measure_js)
            self.assertEqual(before["markTags"], 0)

            # Create overlapping comments via API -> SSE applies CSS Custom Highlights without mutating DOM
            self.cdp.eval_json("""(async () => {
                await fetch('/__comments', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ author: 'A', quote: 'word5 word6 word7 word8 word9', content: 'First overlap' })
                });
                await fetch('/__comments', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ author: 'B', quote: 'word7 word8 word9 word10 word11', content: 'Second overlap' })
                });
                return true;
            })()""", await_promise=True)
            self.cdp.wait_until(
                lambda: doc_eval(self.cdp, "Boolean(win.CSS.highlights && (win.CSS.highlights.size > 0))"),
                "CSS Custom Highlights registered",
            )
            after = doc_eval(self.cdp, measure_js)
            self.assertEqual(after["markTags"], 0)
            self.assertEqual(len(after["lines"]), len(before["lines"]))
            self.assertAlmostEqual(after["p2Top"], before["p2Top"], delta=0.1)
            for l1, l2 in zip(before["lines"], after["lines"]):
                for a, b in zip(l1, l2):
                    self.assertAlmostEqual(a, b, delta=0.1)

    def test_duplicate_comment_anchors_preserve_occurrence(self):
        body = (
            '<p id="occ0">Repeated exact sentence for testing.</p>'
            '<p id="occ1">Repeated exact sentence for testing.</p>'
            '<p id="occ2">Repeated exact sentence for testing.</p>'
        )
        proj = self._make_project("dup-anchors", body)
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            turn_pages_off(self.cdp)
            drag_select_in_draft(self.cdp, "#occ1")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("getComputedStyle(document.getElementById('__selection_comment_btn')).display !== 'none'"),
                "selection comment button for duplicate sentence",
            )
            self.cdp.wait_layout_stable()
            self.cdp.click_element("#__selection_comment_btn")
            self.cdp.insert_text("Comment on second occurrence")
            self.cdp.press_key("Enter", code="Enter", modifiers=2, windows_vk=13)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__comments_list').textContent.includes('Comment on second occurrence')"),
                "duplicate anchor comment posted",
            )

            # Reload and verify CSS Custom Highlight range belongs EXCLUSIVELY to #occ1
            self.cdp.navigate(f"{url}/?rev=clean")
            wait_ready(self.cdp)
            hit_ids = doc_eval(
                self.cdp,
                """(() => {
                    const out = [];
                    win.CSS.highlights.forEach((hl) => {
                        hl.forEach((range) => {
                            const el = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
                            const p = el && el.closest('p[id]');
                            if (p) out.push(p.id);
                        });
                    });
                    return out;
                })()""",
            )
            self.assertEqual(hit_ids, ["occ1"])
            saved = json.loads((proj / "comments.json").read_text(encoding="utf-8"))
            self.assertEqual(saved[0].get("occurrence"), 1)

    def test_diff_hunk_navigation_in_pages_mode(self):
        p_v1 = [f'<p style="min-height:42px;">Base paragraph {i:02d} stable content line.</p>' for i in range(1, 61)]
        p_v2 = list(p_v1)
        p_v2[1] = '<p style="min-height:42px;">Edited FIRST hunk on page one content.</p>'
        p_v2[50] = '<p style="min-height:42px;">Edited SECOND hunk far down on later page.</p>'
        proj = self._make_project("diff-nav-pages", "".join(p_v1))
        with running_server(proj) as (url, _port, _proc, _stderr):
            time.sleep(0.25)
            (proj / "index.html").write_text(SHELL.format(body="".join(p_v2)), encoding="utf-8")
            time.sleep(0.35)
            self.cdp.navigate(f"{url}/")
            turn_pages_on(self.cdp)
            self.cdp.click_element("#__diff_next")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const scrollEl = document.getElementById('__doc_scroll');
                    const doc = window.__ld.getDraftDoc();
                    const focused = doc ? doc.querySelectorAll('.ld-sheet-clone .__diff_focus').length : 0;
                    return scrollEl.scrollTop > 400 && focused > 0;
                })()"""),
                "diff next scrolled visible second hunk into viewport in Pages mode",
                timeout=6.0,
            )

    def test_clicking_history_commit_jumps_to_diff_in_flow_and_pages_modes(self):
        p_v1 = [f'<p style="min-height:42px;">Base paragraph {i:02d} stable content line.</p>' for i in range(1, 61)]
        p_v2 = list(p_v1)
        p_v2[51] = '<p style="min-height:42px;">Commit TWO far down edit near the end of document.</p>'
        p_v3 = list(p_v2)
        p_v3[1] = '<p style="min-height:42px;">Commit THREE top edit on page one.</p>'
        proj = self._make_project("hist-jump", "".join(p_v1))
        with running_server(proj) as (url, _port, _proc, _stderr):
            time.sleep(0.25)
            (proj / "index.html").write_text(SHELL.format(body="".join(p_v2)), encoding="utf-8")
            time.sleep(0.35)
            (proj / "index.html").write_text(SHELL.format(body="".join(p_v3)), encoding="utf-8")
            time.sleep(0.35)

            self.cdp.navigate(f"{url}/")
            wait_ready(self.cdp)

            # History items order: [0] Clean View, [1] Latest (v3), [2] v2, [3] v1 (Initial)
            # 1) Flow mode: click commit v2 (far down) -> jumps down to v2's diff hunk
            self.cdp.click_element("#__hist_list li:nth-child(3) .hist-item")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const s = document.getElementById('__doc_scroll');
                    const doc = window.__ld.getDraftDoc();
                    const focus = doc ? doc.querySelector('#__ld_source .__diff_focus') : null;
                    return window.__ld.ready && s.scrollTop > 500 && Boolean(focus);
                })()"""),
                "clicking older commit scrolled down to its diff hunk in Flow mode",
                timeout=6.0,
            )

            # 2) Flow mode: click Latest (v3, near top) -> jumps back up to v3's diff hunk
            self.cdp.click_element("#__hist_list li:nth-child(2) .hist-item")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const s = document.getElementById('__doc_scroll');
                    const doc = window.__ld.getDraftDoc();
                    const focus = doc ? doc.querySelector('#__ld_source .__diff_focus') : null;
                    return window.__ld.ready && s.scrollTop < 250 && Boolean(focus);
                })()"""),
                "clicking latest commit jumped back up to top diff hunk in Flow mode",
                timeout=6.0,
            )

            # 3) Re-clicking already-active commit after scrolling away still jumps back to its diff hunk
            self.cdp.eval_json("(() => { document.getElementById('__doc_scroll').scrollTop = 1800; return true; })()")
            self.cdp.click_element("#__hist_list li:nth-child(2) .hist-item")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("window.__ld.ready && document.getElementById('__doc_scroll').scrollTop < 250"),
                "re-clicking active commit jumped back to its first diff hunk",
                timeout=6.0,
            )

            # 4) Pages mode: click commit v2 -> jumps to its diff hunk on the later page
            turn_pages_on(self.cdp)
            self.cdp.click_element("#__hist_list li:nth-child(3) .hist-item")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const s = document.getElementById('__doc_scroll');
                    const doc = window.__ld.getDraftDoc();
                    const focused = doc ? doc.querySelectorAll('.ld-sheet-clone .__diff_focus').length : 0;
                    return window.__ld.ready && s.scrollTop > 500 && focused > 0;
                })()"""),
                "clicking commit scrolled to its diff hunk in Pages mode",
                timeout=6.0,
            )

    def test_word_count_accuracy_and_boundaries(self):
        def sec(sec_id: str, n: int, max_w: int = 100, excl: str = ""):
            words = " ".join(f"w{i}" for i in range(1, n + 1))
            attr = f' data-limit-exclude="{excl}"' if excl else ""
            heading = "<h2>Excluded Title Words Here</h2>" if excl else ""
            return f'<section id="{sec_id}" data-limit-label="{sec_id}" data-word-max="{max_w}"{attr}>{heading}<p>{words}</p></section>'

        multi_p = '<section id="multi" data-limit-label="multi" data-word-max="20"><p>one two</p><p>three four</p><p>five<br>six</p></section>'
        body = sec("s99", 99) + sec("s100", 100, excl="h2") + sec("s101", 101) + multi_p
        proj = self._make_project("wc-bounds", body)
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            wait_ready(self.cdp)
            res = self.cdp.eval_json("""(() => {
                const out = {};
                for (const id of ['s99', 's100', 's101', 'multi']) {
                    const b = document.querySelector(`#__bracket_layer .__section_wc_bracket[data-section-id="${id}"]`);
                    out[id] = {
                        num: b.querySelector('.__wc_num').textContent.trim(),
                        over: b.classList.contains('over'),
                    };
                }
                return out;
            })()""")
            self.assertEqual(res["s99"], {"num": "99", "over": False})
            self.assertEqual(res["s100"], {"num": "100", "over": False})
            self.assertEqual(res["s101"], {"num": "101", "over": True})
            self.assertEqual(res["multi"], {"num": "6", "over": False})

    def test_responsive_breakpoints_and_hit_testing(self):
        proj = self._make_project(
            "breakpoints",
            '<section data-word-max="50"><h2>Title</h2><p>Responsive check text with words.</p></section>',
        )
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            wait_ready(self.cdp)
            for w in (320, 599, 600, 601, 768, 899, 900, 901, 1000, 1280, 1440, 1920):
                self.cdp.set_viewport(w, 900)
                self.cdp.wait_until(
                    lambda w=w: self.cdp.eval_json(f"window.innerWidth === {w}"),
                    f"viewport {w}",
                )
                self.cdp.wait_layout_stable()
                check = self.cdp.eval_json("""(() => {
                    const theme = document.getElementById('__mat_dark_btn');
                    const tr = theme.getBoundingClientRect();
                    const hit = document.elementFromPoint(tr.left + tr.width / 2, tr.top + tr.height / 2);
                    const themeHitOk = !!(hit && (hit === theme || theme.contains(hit)));
                    const themeInVp = tr.left >= -1 && tr.right <= window.innerWidth + 1 && tr.top >= -1 && tr.bottom <= window.innerHeight + 1;
                    const menu = document.getElementById('__mobile_menu_btn');
                    const menuVisible = menu && getComputedStyle(menu).display !== 'none';
                    return { themeHitOk, themeInVp, menuVisible };
                })()""")
                self.assertTrue(check["themeHitOk"] and check["themeInVp"], f"w={w}: {check}")
                if w <= 900:
                    self.assertTrue(check["menuVisible"], f"mobile menu hidden at w={w}")
            self.assertEqual(self.cdp.exceptions, [])

    def test_stateful_ui_sequence_explorer(self):
        paras = [f'<p>Seq line {i:02d}: state exploration paragraph content.</p>' for i in range(1, 51)]
        pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
        proj = self._make_project(
            "state-seq",
            "".join(paras),
            materials={
                "notes.html": "<!doctype html><html><body><p>Material notes text.</p></body></html>",
                "doc.pdf": pdf_bytes,
            },
        )
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.clear_errors()
            self.cdp.navigate(f"{url}/?rev=clean")
            wait_ready(self.cdp)
            steps = [
                ("pages_on", "document.getElementById('__page_breaks_btn').click()"),
                ("collapse_comments", "document.getElementById('__toggle_comments_btn').click()"),
                ("zoom_out", "document.querySelector('#__zoom_controls button[data-zoom=\"out\"]').click()"),
                ("theme_next_1", "document.getElementById('__mat_dark_btn').click()"),
                ("tab_html", "document.querySelector('#__top_tablist button[data-tab=\"m0\"]').click()"),
                ("twocol_on", "document.getElementById('__mat_twocol_btn').click()"),
                ("tab_pdf", "document.querySelector('#__top_tablist button[data-tab=\"m1\"]').click()"),
                ("theme_next_2", "document.getElementById('__mat_dark_btn').click()"),
                ("tab_html_back", "document.querySelector('#__top_tablist button[data-tab=\"m0\"]').click()"),
                ("twocol_off", "document.getElementById('__mat_twocol_btn').click()"),
                ("tab_work", "document.querySelector('#__top_tablist button[data-tab=\"work\"]').click()"),
                ("zoom_reset", "document.querySelector('#__zoom_controls button[data-zoom=\"reset\"]').click()"),
                ("reopen_comments", "document.getElementById('__reopen_comments_btn').click()"),
                ("pages_off", "document.getElementById('__page_breaks_btn').click()"),
                ("theme_next_3", "document.getElementById('__mat_dark_btn').click()"),
            ]
            for name, js in steps:
                wait_render_after(self.cdp, f"({js}, true)")
                inv = self.cdp.eval_json("""({
                    activeTabs: document.querySelectorAll('#__top_tablist button[aria-selected="true"]').length,
                    zoomLabels: document.querySelectorAll('#__zoom_label').length,
                    themeBtns: document.querySelectorAll('#__mat_dark_btn').length,
                })""")
                self.assertEqual(inv["activeTabs"], 1, f"step={name}: {inv}")
                self.assertEqual(inv["zoomLabels"], 1, f"step={name}: {inv}")
                self.assertEqual(inv["themeBtns"], 1, f"step={name}: {inv}")
            self.assertEqual(self.cdp.exceptions, [])

    def test_keyboard_shortcuts_across_shell_draft_materials_and_projects(self):
        # Minimal valid 1-page PDF so PDF.js renders inside the viewer instead of native plugin fallback
        pdf_bytes = (
            b"%PDF-1.4\n"
            b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
            b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n"
            b"xref\n0 4\n0000000000 65535 f \n0000000009 00000 n \n0000000054 00000 n \n0000000105 00000 n \n"
            b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n173\n%%EOF\n"
        )
        root = self.tmp_root / "kb-multi"
        root.mkdir(parents=True, exist_ok=True)
        alpha = self._make_project(
            "kb-multi/alpha",
            "<h1>Alpha Title</h1><p id='ap'>Alpha body paragraph for shortcut checks.</p>",
            materials={
                "notes.html": "<!doctype html><html><body><p>Alpha HTML notes.</p></body></html>",
                "guide.pdf": pdf_bytes,
            },
        )
        beta = self._make_project(
            "kb-multi/beta",
            "<h1>Beta Title</h1><p id='bp'>Beta body paragraph.</p>",
        )
        manifest = root / "projects.json"
        manifest.write_text(
            json.dumps([
                {"id": "alpha", "title": "Alpha Assignment", "path": str(alpha)},
                {"id": "beta", "title": "Beta Assignment", "path": str(beta)},
            ]),
            encoding="utf-8",
        )

        with running_server(manifest) as (url, _port, _proc, _stderr):
            self.cdp.clear_errors()
            self.cdp.navigate(f"{url}/p/alpha/?rev=clean")
            wait_ready(self.cdp)

            # 1. Shell focus: Ctrl+K, Ctrl+Space, Alt+J, Escape
            self.cdp.press_key("k", code="KeyK", modifiers=2, windows_vk=75)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__spotlight_dialog').open && document.activeElement?.id === '__spotlight_input'"),
                "Ctrl+K opens spotlight and focuses input from shell",
            )
            self.cdp.press_key("Escape", code="Escape", windows_vk=27)
            self.cdp.wait_until(lambda: self.cdp.eval_json("!document.getElementById('__spotlight_dialog').open"), "Esc closes spotlight")

            self.cdp.press_key(" ", code="Space", modifiers=2, windows_vk=32)
            self.cdp.wait_until(lambda: self.cdp.eval_json("document.getElementById('__spotlight_dialog').open"), "Ctrl+Space opens spotlight")
            self.cdp.press_key("Escape", code="Escape", windows_vk=27)

            self.cdp.press_key("j", code="KeyJ", modifiers=1, windows_vk=74)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__spotlight_dialog').open && document.getElementById('__spotlight_input').getAttribute('aria-label') === 'Jump to a destination'"),
                "Alt+J opens destinations mode",
            )
            self.cdp.press_key("Escape", code="Escape", windows_vk=27)

            # 2. Draft iframe focus: real click inside #__draft_frame, then Ctrl+K
            pt = self.cdp.eval_json("(() => { const r = document.getElementById('__draft_frame').getBoundingClientRect(); return { x: r.left + 120, y: r.top + 120 }; })()")
            self.cdp._mouse("mouseMoved", pt["x"], pt["y"])
            self.cdp._mouse("mousePressed", pt["x"], pt["y"], buttons=1)
            self.cdp._mouse("mouseReleased", pt["x"], pt["y"], buttons=0)
            self.cdp.press_key("k", code="KeyK", modifiers=2, windows_vk=75)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__spotlight_dialog').open && document.activeElement?.id === '__spotlight_input'"),
                "Ctrl+K works from focused draft iframe",
            )
            self.cdp.press_key("Escape", code="Escape", windows_vk=27)

            # 3. Flip between Files: bare '2' -> HTML material, click inside HTML material iframe -> Ctrl+K works!
            self.cdp.press_key("2", code="Digit2", windows_vk=50)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("window.__ld.snapshot().activeTab === 'm0' && Boolean(document.querySelector('#__material_viewer iframe.__mat_frame.active')?.contentDocument?.body)"),
                "key 2 switches to HTML material tab",
            )
            self.cdp.wait_layout_stable()
            self.cdp._mouse("mouseMoved", 400, 300)
            self.cdp._mouse("mousePressed", 400, 300, buttons=1)
            self.cdp._mouse("mouseReleased", 400, 300, buttons=0)
            self.cdp.press_key("k", code="KeyK", modifiers=2, windows_vk=75)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__spotlight_dialog').open && document.activeElement?.id === '__spotlight_input'"),
                "Ctrl+K works from focused sandboxed HTML material iframe",
            )
            self.cdp.press_key("Escape", code="Escape", windows_vk=27)

            # Double-column spread shortcut Alt+Shift+D on HTML material (modifiers: Alt=1 | Shift=8 = 9)
            self.cdp.press_key("D", code="KeyD", modifiers=9, windows_vk=68)
            self.cdp.wait_until(lambda: self.cdp.eval_json("document.body.classList.contains('__mat_two_col')"), "Alt+Shift+D enables spread")
            self.cdp.press_key("D", code="KeyD", modifiers=9, windows_vk=68)
            self.cdp.wait_until(lambda: self.cdp.eval_json("!document.body.classList.contains('__mat_two_col')"), "Alt+Shift+D disables spread")

            # ']' advances to PDF tab ('m1'), click inside PDF viewer iframe -> Ctrl+K AND '1' both work!
            self.cdp.press_key("]", code="BracketRight", windows_vk=221)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "window.__ld.snapshot().activeTab === 'm1' "
                    "&& Boolean(document.querySelector('#__material_viewer iframe.__pdf_viewer_frame.active')?.contentDocument?.getElementById('toolbar'))"
                ),
                "key ] switches to PDF tab",
            )
            self.cdp.wait_layout_stable()
            # Focus the PDF viewer toolbar area (guaranteed inside pdf-viewer.html document)
            self.cdp._mouse("mouseMoved", 300, 110)
            self.cdp._mouse("mousePressed", 300, 110, buttons=1)
            self.cdp._mouse("mouseReleased", 300, 110, buttons=0)
            self.cdp.press_key("k", code="KeyK", modifiers=2, windows_vk=75)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__spotlight_dialog').open && document.activeElement?.id === '__spotlight_input'"),
                "Ctrl+K works from focused PDF viewer iframe",
            )
            self.cdp.press_key("Escape", code="Escape", windows_vk=27)

            # Re-focus PDF iframe and press '1' to jump straight back to My Work
            self.cdp._mouse("mouseMoved", 300, 110)
            self.cdp._mouse("mousePressed", 300, 110, buttons=1)
            self.cdp._mouse("mouseReleased", 300, 110, buttons=0)
            self.cdp.press_key("1", code="Digit1", windows_vk=49)
            self.cdp.wait_until(lambda: self.cdp.eval_json("window.__ld.snapshot().activeTab === 'work'"), "key 1 returns from PDF to My Work")

            # Alt+ArrowRight / Alt+ArrowLeft cycle File tabs cleanly
            self.cdp.press_key("ArrowRight", code="ArrowRight", modifiers=1, windows_vk=39)
            self.cdp.wait_until(lambda: self.cdp.eval_json("window.__ld.snapshot().activeTab === 'm0'"), "Alt+ArrowRight -> m0")
            self.cdp.press_key("ArrowLeft", code="ArrowLeft", modifiers=1, windows_vk=37)
            self.cdp.wait_until(lambda: self.cdp.eval_json("window.__ld.snapshot().activeTab === 'work'"), "Alt+ArrowLeft -> work")

            # 4. View & layout shortcuts: Alt+Shift+B (Pages), Alt+Shift+H (History), Alt+Shift+C (Comments), Alt+Shift+T (Theme), ? (Shortcuts)
            self.cdp.press_key("B", code="KeyB", modifiers=9, windows_vk=66)
            self.cdp.wait_until(lambda: self.cdp.eval_json("window.__ld.ready && window.__ld.snapshot().pagesOn"), "Alt+Shift+B -> Pages On")
            self.cdp.press_key("B", code="KeyB", modifiers=9, windows_vk=66)
            self.cdp.wait_until(lambda: self.cdp.eval_json("window.__ld.ready && !window.__ld.snapshot().pagesOn"), "Alt+Shift+B -> Pages Off")

            self.cdp.press_key("H", code="KeyH", modifiers=9, windows_vk=72)
            self.cdp.wait_until(lambda: self.cdp.eval_json("document.body.classList.contains('__history_collapsed')"), "Alt+Shift+H collapses history")
            self.cdp.press_key("H", code="KeyH", modifiers=9, windows_vk=72)
            self.cdp.wait_until(lambda: self.cdp.eval_json("!document.body.classList.contains('__history_collapsed')"), "Alt+Shift+H reopens history")

            self.cdp.press_key("C", code="KeyC", modifiers=9, windows_vk=67)
            self.cdp.wait_until(lambda: self.cdp.eval_json("document.body.classList.contains('__comments_collapsed')"), "Alt+Shift+C collapses comments")
            self.cdp.press_key("C", code="KeyC", modifiers=9, windows_vk=67)
            self.cdp.wait_until(lambda: self.cdp.eval_json("!document.body.classList.contains('__comments_collapsed')"), "Alt+Shift+C reopens comments")

            mode_before = self.cdp.eval_json("document.documentElement.dataset.themeMode")
            self.cdp.press_key("T", code="KeyT", modifiers=9, windows_vk=84)
            self.cdp.wait_until(lambda: self.cdp.eval_json(f"document.documentElement.dataset.themeMode !== {json.dumps(mode_before)}"), "Alt+Shift+T cycles theme")

            self.cdp.press_key("?", code="Slash", modifiers=8, windows_vk=191)
            self.cdp.wait_until(lambda: self.cdp.eval_json("document.getElementById('__shortcuts_dialog').open && document.querySelectorAll('#__shortcuts_list .__dg_shortcut_row').length >= 15"), "? opens shortcuts dialog")
            self.cdp.press_key("Escape", code="Escape", windows_vk=27)

            # 5. Bare keys do NOT hijack typing inside an input/textarea, while Ctrl+K still works
            self.cdp.eval_json("""(() => {
                const box = document.getElementById('__new_comment_box');
                box.hidden = false;
                const ta = document.getElementById('__new_comment_text');
                ta.value = '';
                ta.focus();
                return true;
            })()""")
            self.cdp.press_key("2", code="Digit2", windows_vk=50)
            self.cdp.press_key("]", code="BracketRight", windows_vk=221)
            self.cdp.press_key("?", code="Slash", modifiers=8, windows_vk=191)
            self.assertEqual(self.cdp.eval_json("window.__ld.snapshot().activeTab"), "work")
            self.assertFalse(self.cdp.eval_json("document.getElementById('__shortcuts_dialog').open"))
            self.cdp.press_key("k", code="KeyK", modifiers=2, windows_vk=75)
            self.cdp.wait_until(lambda: self.cdp.eval_json("document.getElementById('__spotlight_dialog').open"), "Ctrl+K works even from textarea")
            self.cdp.press_key("Escape", code="Escape", windows_vk=27)
            self.cdp.eval_json("(document.getElementById('__new_comment_box').hidden = true, document.activeElement?.blur(), true)")

            # 6. Flip between Assignments (projects) smoothly WITHOUT full page reload!
            inst_id = self.cdp.eval_json("window.__ldInstanceId")
            self.cdp.press_key("ArrowRight", code="ArrowRight", modifiers=9, windows_vk=39)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "location.pathname === '/p/beta/' && Boolean(window.__ld && window.__ld.ready) "
                    "&& window.__ld.getDraftDoc()?.querySelector('h1')?.textContent.trim() === 'Beta Title'"
                ),
                "Alt+Shift+ArrowRight smoothly switches to Beta assignment",
                timeout=6.0,
            )
            self.assertEqual(self.cdp.eval_json("window.__ldInstanceId"), inst_id, "Assignment switch unexpectedly reloaded the shell!")

            self.cdp.press_key("!", code="Digit1", modifiers=9, windows_vk=49)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "location.pathname === '/p/alpha/' && Boolean(window.__ld && window.__ld.ready) "
                    "&& window.__ld.getDraftDoc()?.querySelector('h1')?.textContent.trim() === 'Alpha Title'"
                ),
                "Alt+Shift+1 smoothly switches back to Alpha assignment",
                timeout=6.0,
            )
            self.assertEqual(self.cdp.eval_json("window.__ldInstanceId"), inst_id, "Assignment switch back unexpectedly reloaded the shell!")

            # Browser Back also returns to Beta smoothly without reloading the shell
            self.cdp.eval_json("(history.back(), true)")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "location.pathname === '/p/beta/' && Boolean(window.__ld && window.__ld.ready) "
                    "&& window.__ld.getDraftDoc()?.querySelector('h1')?.textContent.trim() === 'Beta Title'"
                ),
                "history.back() smoothly returns to Beta assignment",
                timeout=6.0,
            )
            self.assertEqual(self.cdp.eval_json("window.__ldInstanceId"), inst_id)
            self.assertEqual(self.cdp.exceptions, [])

    def test_pages_mode_is_scoped_per_assignment(self):
        alpha = self._make_project("pages-scope-alpha", "<h1>Alpha Doc</h1><p>Alpha assignment body.</p>")
        beta = self._make_project("pages-scope-beta", "<h1>Beta Doc</h1><p>Beta assignment body.</p>")
        cfg = alpha.parent / "projects_pages_scope.json"
        cfg.write_text(
            json.dumps([
                {"id": "alpha", "title": "Alpha", "path": str(alpha)},
                {"id": "beta", "title": "Beta", "path": str(beta)},
            ]),
            encoding="utf-8",
        )
        with running_server(cfg) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/p/alpha/")
            wait_ready(self.cdp)
            self.assertFalse(self.cdp.eval_json("window.__ld.snapshot().pagesOn"))

            # Turn Pages On for Alpha only
            turn_pages_on(self.cdp)
            self.assertTrue(self.cdp.eval_json("window.__ld.snapshot().pagesOn"))

            # Switch to Beta -> Pages MUST remain Off on Beta
            self.cdp.click_element('button.proj-tab[data-project="beta"]')
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "location.pathname === '/p/beta/' && Boolean(window.__ld && window.__ld.ready) "
                    "&& window.__ld.getDraftDoc()?.querySelector('h1')?.textContent.trim() === 'Beta Doc'"
                ),
                "switched to Beta",
                timeout=6.0,
            )
            self.assertFalse(self.cdp.eval_json("window.__ld.snapshot().pagesOn"))
            self.assertEqual(self.cdp.eval_json("window.__ld.snapshot().sliceCount"), 0)

            # Switch back to Alpha -> Alpha remembers Pages: On
            self.cdp.click_element('button.proj-tab[data-project="alpha"]')
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "location.pathname === '/p/alpha/' && Boolean(window.__ld && window.__ld.ready) "
                    "&& window.__ld.getDraftDoc()?.querySelector('h1')?.textContent.trim() === 'Alpha Doc'"
                ),
                "switched back to Alpha",
                timeout=6.0,
            )
            self.assertTrue(self.cdp.eval_json("window.__ld.snapshot().pagesOn"))
            self.assertGreaterEqual(self.cdp.eval_json("window.__ld.snapshot().sliceCount"), 1)

            # Reloading each assignment directly still honors its own Pages preference
            self.cdp.navigate(f"{url}/p/beta/")
            wait_ready(self.cdp)
            self.assertFalse(self.cdp.eval_json("window.__ld.snapshot().pagesOn"))

            self.cdp.navigate(f"{url}/p/alpha/")
            wait_ready(self.cdp)
            self.assertTrue(self.cdp.eval_json("window.__ld.snapshot().pagesOn"))
            self.assertEqual(self.cdp.exceptions, [])

    def test_pdf_smart_dark_preserves_dark_slides_and_photos(self):
        pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
        proj = self._make_project(
            "pdf-smart-dark",
            "<p>Draft</p>",
            materials={"slides.pdf": pdf_bytes},
        )
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/")
            wait_ready(self.cdp)
            self.cdp.eval_json("""(() => {
                localStorage.setItem('live_doc_prefs_v2', JSON.stringify({ themeMode: 'dark' }));
                return true;
            })()""")
            self.cdp.navigate(f"{url}/__pdf_viewer?src=/materials/slides.pdf")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("Boolean(window.__pdfSmartDark && document.getElementById('theme_flip_btn'))"),
                "pdf viewer loaded with smart-dark helper",
            )
            self.assertEqual(self.cdp.eval_json("document.documentElement.dataset.pdfTheme"), "smart-dark")

            res = self.cdp.eval_json("""(() => {
                const { applySmartDarkToCanvas, isPhotographicRegion } = window.__pdfSmartDark;

                // 1) Light slide (#ece9e5 bg, black ink, blue link accent, and a masked photo block with gold + mid-gray pixels)
                const c1 = document.createElement('canvas');
                c1.width = 200; c1.height = 100;
                const ctx1 = c1.getContext('2d', { willReadFrequently: true });
                ctx1.fillStyle = '#ece9e5';
                ctx1.fillRect(0, 0, 200, 100);
                ctx1.fillStyle = '#111111';
                ctx1.fillRect(10, 10, 40, 20);
                ctx1.fillStyle = '#1d4ed8';
                ctx1.fillRect(10, 45, 40, 20);
                ctx1.fillStyle = '#d49b38';
                ctx1.fillRect(130, 0, 70, 100);
                ctx1.fillStyle = '#808080';
                ctx1.fillRect(150, 10, 20, 20);
                const mask1 = new Uint8Array(200 * 100);
                for (let y = 0; y < 100; y++) {
                    for (let x = 130; x < 200; x++) mask1[y * 200 + x] = 255;
                }
                const photoImg = ctx1.getImageData(130, 0, 70, 100).data;
                const isPhoto = isPhotographicRegion(photoImg, 70, 100, mask1, 130, 0, 200, 0.35);
                const mode1 = applySmartDarkToCanvas(c1, ctx1, mask1);
                const bg1 = Array.from(ctx1.getImageData(80, 50, 1, 1).data.slice(0, 3));
                const ink1 = Array.from(ctx1.getImageData(20, 20, 1, 1).data.slice(0, 3));
                const link1 = Array.from(ctx1.getImageData(20, 55, 1, 1).data.slice(0, 3));
                const ph1 = Array.from(ctx1.getImageData(160, 50, 1, 1).data.slice(0, 3));
                const phGray1 = Array.from(ctx1.getImageData(160, 20, 1, 1).data.slice(0, 3));

                // 2) Already-dark slide (#101215 bg, white text) MUST stay dark (never invert to white!)
                const c2 = document.createElement('canvas');
                c2.width = 200; c2.height = 100;
                const ctx2 = c2.getContext('2d', { willReadFrequently: true });
                ctx2.fillStyle = '#101215';
                ctx2.fillRect(0, 0, 200, 100);
                ctx2.fillStyle = '#f5f5f5';
                ctx2.fillRect(10, 10, 40, 20);
                const mode2 = applySmartDarkToCanvas(c2, ctx2, new Uint8Array(200 * 100));
                const bg2 = Array.from(ctx2.getImageData(100, 50, 1, 1).data.slice(0, 3));
                const ink2 = Array.from(ctx2.getImageData(20, 20, 1, 1).data.slice(0, 3));

                // 3) Full-page white monochrome scan (textbook scan) is NOT treated as a photo -> gets dark-themed
                const scanMask = new Uint8Array(200 * 100).fill(255);
                const c3 = document.createElement('canvas');
                c3.width = 200; c3.height = 100;
                const ctx3 = c3.getContext('2d', { willReadFrequently: true });
                ctx3.fillStyle = '#ffffff';
                ctx3.fillRect(0, 0, 200, 100);
                ctx3.fillStyle = '#111111';
                ctx3.fillRect(10, 10, 100, 10);
                const scanIsPhoto = isPhotographicRegion(ctx3.getImageData(0, 0, 200, 100).data, 200, 100, scanMask, 0, 0, 200, 1.0);

                // 4) .pdf-page container MUST have 0px CSS borders so box-sizing never clips bottom/right PDF text
                const probePage = document.createElement('div');
                probePage.className = 'pdf-page';
                probePage.style.width = '400px';
                probePage.style.height = '300px';
                const probeCanvas = document.createElement('canvas');
                probeCanvas.style.width = '400px';
                probeCanvas.style.height = '300px';
                probePage.appendChild(probeCanvas);
                document.body.appendChild(probePage);
                const cs = getComputedStyle(probePage);
                const borderSum =
                    parseFloat(cs.borderTopWidth) + parseFloat(cs.borderBottomWidth) +
                    parseFloat(cs.borderLeftWidth) + parseFloat(cs.borderRightWidth);
                const canvasClipped =
                    probeCanvas.getBoundingClientRect().bottom > probePage.getBoundingClientRect().bottom + 0.1 ||
                    probeCanvas.getBoundingClientRect().right > probePage.getBoundingClientRect().right + 0.1;
                probePage.remove();

                return { isPhoto, mode1, bg1, ink1, link1, ph1, phGray1, mode2, bg2, ink2, scanIsPhoto, borderSum, canvasClipped };
            })()""")

            self.assertTrue(res["isPhoto"])
            self.assertEqual(res["mode1"], "smart-dark")
            self.assertLess(max(res["bg1"]), 60, f"Light slide bg should become dark slate, got {res['bg1']}")
            self.assertGreater(min(res["ink1"]), 190, f"Dark ink should become crisp light ink, got {res['ink1']}")
            self.assertGreater(res["link1"][2], res["link1"][0] + 40, f"Blue accent should preserve blue hue, got {res['link1']}")
            self.assertEqual(res["ph1"], [212, 155, 56], "Masked photo must stay bit-for-bit uninverted")
            self.assertEqual(res["phGray1"], [128, 128, 128], "Mid-gray pixels inside photo mask must stay uninverted")

            self.assertEqual(res["mode2"], "already-dark")
            self.assertEqual(res["bg2"], [16, 18, 21], "Already-dark slide must NOT invert to white")
            self.assertEqual(res["ink2"], [245, 245, 245])
            self.assertFalse(res["scanIsPhoto"], "Full-page monochrome scan should still dark-theme")
            self.assertEqual(res["borderSum"], 0.0, ".pdf-page must use box-shadow rather than CSS border to avoid clipping PDF canvas edges")
            self.assertFalse(res["canvasClipped"], "PDF canvas bottom/right edge must never clip inside .pdf-page")

            # Toolbar toggle switches between smart-dark and original while preserving site dark chrome
            self.cdp.click_element("#theme_flip_btn")
            self.assertEqual(self.cdp.eval_json("document.documentElement.dataset.pdfTheme"), "original")
            self.assertEqual(self.cdp.eval_json("document.documentElement.dataset.theme"), "dark")
            self.cdp.click_element("#theme_flip_btn")
            self.assertEqual(self.cdp.eval_json("document.documentElement.dataset.pdfTheme"), "smart-dark")

            # Parent theme postMessage dynamically switches PDF viewer between light/original and dark/smart-dark
            self.cdp.eval_json("(() => { window.postMessage({ type: 'live-doc-theme', resolved: 'light' }, location.origin); return true; })()")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.documentElement.dataset.theme === 'light' && document.documentElement.dataset.pdfTheme === 'original'"),
                "postMessage light -> original PDF theme",
            )
            self.cdp.eval_json("(() => { window.postMessage({ type: 'live-doc-theme', resolved: 'dark' }, location.origin); return true; })()")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.documentElement.dataset.theme === 'dark' && document.documentElement.dataset.pdfTheme === 'smart-dark'"),
                "postMessage dark -> smart-dark PDF theme",
            )


if __name__ == "__main__":
    unittest.main()
