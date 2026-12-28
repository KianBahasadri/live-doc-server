"""Real-input browser workflow, oracle, breakpoint, and stateful sequence tests."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from support.cdp import CDPClient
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
            self.cdp.click_element("#__page_breaks_btn")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json(
                    "document.body.classList.contains('__paged_active') "
                    "&& document.querySelectorAll('#__paged_view .__page_sheet').length >= 3"
                ),
                "Pages mode active",
            )
            self.cdp.wait_layout_stable()

            # Drag-select a paragraph on the final page inside #__paged_view
            sel_info = self.cdp.eval_json("""(() => {
                const sheets = document.querySelectorAll('#__paged_view .__page_sheet');
                const last = sheets[sheets.length - 1];
                const vr = last.querySelector('.__page_viewport').getBoundingClientRect();
                const ps = Array.from(last.querySelectorAll('.__page_clone p[data-idx]'));
                const target = ps.find(p => {
                    const r = p.getBoundingClientRect();
                    return r.top >= vr.top + 4 && r.bottom <= vr.bottom - 4 && p.textContent.includes('Paragraph 68');
                }) || ps.reverse().find(p => {
                    const r = p.getBoundingClientRect();
                    return r.top >= vr.top + 4 && r.bottom <= vr.bottom - 4;
                });
                if (!target) return { error: 'no visible target on last sheet' };
                target.scrollIntoView({ behavior: 'instant', block: 'center' });
                const r = target.getBoundingClientRect();
                return { idx: target.getAttribute('data-idx'), text: target.textContent.trim(), x: r.left, y: r.top };
            })()""")
            self.assertNotIn("error", sel_info, sel_info)
            target_sel = f'#__paged_view .__page_sheet:last-of-type .__page_clone p[data-idx="{sel_info["idx"]}"]'
            self.cdp.drag_select_element(target_sel)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("getComputedStyle(document.getElementById('__selection_comment_btn')).display !== 'none'"),
                "floating comment button visible in Pages mode",
            )
            self.cdp.click_element("#__selection_comment_btn")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("getComputedStyle(document.getElementById('__new_comment_box')).display !== 'none'"),
                "comment composer open",
            )
            self.cdp.insert_text("Pages mode comment works!")
            # Ctrl+Enter (modifiers=2 is Ctrl in CDP)
            self.cdp.press_key("Enter", code="Enter", modifiers=2, windows_vk=13)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__comments_list').textContent.includes('Pages mode comment works!')"),
                "comment posted in sidebar",
            )

            # Reload, jump back to top, click sidebar comment -> scrolls visible mark into viewport!
            self.cdp.navigate(f"{url}/?rev=clean")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.body.classList.contains('__paged_active')"),
                "Pages restored after reload",
            )
            self.cdp.eval_json("(window.scrollTo(0, 0), true)")
            self.cdp.wait_layout_stable()
            self.cdp.click_element("#__comments_list .c-card")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const marks = Array.from(document.querySelectorAll('#__paged_view mark.__comment_hl.active'));
                    return marks.some(m => {
                        const vp = m.closest('.__page_viewport');
                        if (!vp) return false;
                        const mr = m.getBoundingClientRect();
                        const vr = vp.getBoundingClientRect();
                        return mr.bottom > vr.top + 1 && mr.top < vr.bottom - 1 && mr.bottom > 0 && mr.top < window.innerHeight;
                    });
                })()"""),
                "active comment mark visible inside viewport after clicking card in Pages mode",
                timeout=6.0,
            )
            self.assertEqual(self.cdp.exceptions, [])

    def test_duplicate_comment_anchors_preserve_occurrence(self):
        body = (
            '<p id="occ0">Repeated exact sentence for testing.</p>'
            '<p id="occ1">Repeated exact sentence for testing.</p>'
            '<p id="occ2">Repeated exact sentence for testing.</p>'
        )
        proj = self._make_project("dup-anchors", body)
        with running_server(proj) as (url, _port, _proc, _stderr):
            self.cdp.navigate(f"{url}/?rev=clean")
            if self.cdp.eval_json("document.body.classList.contains('__show_page_breaks')"):
                self.cdp.click_element("#__page_breaks_btn")
                self.cdp.wait_layout_stable()
            self.cdp.drag_select_element("#occ1")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("getComputedStyle(document.getElementById('__selection_comment_btn')).display !== 'none'"),
                "selection comment button for duplicate sentence",
            )
            self.cdp.click_element("#__selection_comment_btn")
            self.cdp.insert_text("Comment on second occurrence")
            self.cdp.press_key("Enter", code="Enter", modifiers=2, windows_vk=13)
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.getElementById('__comments_list').textContent.includes('Comment on second occurrence')"),
                "duplicate anchor comment posted",
            )
            # Reload and verify ONLY #occ1 is highlighted
            self.cdp.navigate(f"{url}/?rev=clean")
            marks = self.cdp.eval_json("""({
                occ0: !!document.querySelector('#occ0 mark.__comment_hl'),
                occ1: !!document.querySelector('#occ1 mark.__comment_hl'),
                occ2: !!document.querySelector('#occ2 mark.__comment_hl'),
            })""")
            self.assertEqual(marks, {"occ0": False, "occ1": True, "occ2": False})
            saved = json.loads((proj / "comments.json").read_text(encoding="utf-8"))
            self.assertEqual(saved[0].get("occurrence"), 1)

    def test_diff_hunk_navigation_in_pages_mode(self):
        p_v1 = [f'<p style="min-height:42px;">Base paragraph {i:02d} stable content line.</p>' for i in range(1, 61)]
        p_v2 = list(p_v1)
        p_v2[1] = '<p style="min-height:42px;">Edited FIRST hunk on page one content.</p>'
        p_v2[50] = '<p style="min-height:42px;">Edited SECOND hunk far down on later page.</p>'
        proj = self._make_project("diff-nav-pages", "".join(p_v1))
        with running_server(proj) as (url, _port, _proc, _stderr):
            import time
            time.sleep(0.25)
            (proj / "index.html").write_text(SHELL.format(body="".join(p_v2)), encoding="utf-8")
            time.sleep(0.35)
            self.cdp.navigate(f"{url}/")
            self.cdp.click_element("#__page_breaks_btn")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("document.body.classList.contains('__paged_active')"),
                "Pages active on diff view",
            )
            self.cdp.wait_layout_stable()
            self.cdp.click_element("#__diff_next")
            self.cdp.wait_until(
                lambda: self.cdp.eval_json("""(() => {
                    const els = Array.from(document.querySelectorAll('#__paged_view .__diff_focus'));
                    return els.some(el => {
                        const vp = el.closest('.__page_viewport');
                        if (!vp) return false;
                        const er = el.getBoundingClientRect();
                        const vr = vp.getBoundingClientRect();
                        return er.bottom > vr.top + 1 && er.top < vr.bottom - 1 && er.bottom > 0 && er.top < window.innerHeight;
                    });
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
            self.cdp.wait_layout_stable()
            res = self.cdp.eval_json("""(() => {
                const out = {};
                for (const id of ['s99', 's100', 's101', 'multi']) {
                    const el = document.getElementById(id);
                    const b = el.querySelector('.__section_wc_bracket');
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
            for w in (320, 599, 600, 601, 768, 899, 900, 901, 1000, 1280, 1440, 1920):
                self.cdp.set_viewport(w, 900)
                self.cdp.wait_until(
                    lambda w=w: self.cdp.eval_json(f"window.innerWidth === {w}"),
                    f"viewport {w}",
                )
                self.cdp.wait_pane_relayout_idle()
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
                self.cdp.eval_json(f"({js}, true)")
                self.cdp.wait_pane_relayout_idle()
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
