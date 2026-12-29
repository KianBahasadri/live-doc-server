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


if __name__ == "__main__":
    unittest.main()
