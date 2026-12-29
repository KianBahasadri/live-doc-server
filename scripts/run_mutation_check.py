#!/usr/bin/env python3
"""Baseline-first mutation testing harness for live-doc-server.

Copies live_server.py AND ui/ into each disposable temp workspace, first proves the
unmodified baseline passes each targeted test, then applies realistic defects across
Python and ui/*.js and verifies 100% mutant kill rate.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ORIG_SERVER = ROOT / "live_server.py"
ORIG_UI = ROOT / "ui"
ORIG_TESTS = ROOT / "tests"

MUTANTS = [
    {
        "name": "disable_generic_div_recursion",
        "file": "ui/document.js",
        "target": "    if (STRUCTURAL_CONTAINERS.has(el.tagName) || hasBlockChild(el)) {",
        "replacement": '    if (el.tagName !== "DIV" && (STRUCTURAL_CONTAINERS.has(el.tagName) || hasBlockChild(el))) {',
        "test": "test_pagination.TestLiveServerPagination.test_pages_nested_div_preserves_all_content",
    },
    {
        "name": "cap_paged_zoom_at_100pct",
        "file": "ui/zoom.js",
        "target": "    const scale = fitScale * (state.draftZoom / 100);",
        "replacement": "    const scale = Math.min(state.draftZoom / 100, fitScale);",
        "test": "test_pagination.TestLiveServerPagination.test_pages_relayout_and_multisheet_word_limits",
    },
    {
        "name": "word_limit_off_by_one",
        "file": "ui/text_index.js",
        "target": '    if (max > 0 && n > max) status = "over";',
        "replacement": '    if (max > 0 && n >= max) status = "over";',
        "test": "test_workflows_and_oracles.TestWorkflowsAndOracles.test_word_count_accuracy_and_boundaries",
    },
    {
        "name": "break_html_entity_diff_tokenizer",
        "file": "live_server.py",
        "target": '''    r"""<!--[\\s\\S]*?-->|<[!/A-Za-z][^>"']*(?:(?:"[^"]*"|'[^']*')[^>"']*)*>|&(?:#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);|[&<]|[\\w'’\\-]+|\\s+|[^\\s\\w<&]+"""''',
        "replacement": '''    r"""<[^>]+>|[\\w'’\\-]+|\\s+|[^\\s\\w<]+"""''',
        "test": "test_api_and_security.TestLiveServerAPIAndSecurity.test_diff_html_entities_preserved",
    },
    {
        "name": "break_multi_attr_tag_tokenizer",
        "file": "live_server.py",
        "target": '''    r"""<!--[\\s\\S]*?-->|<[!/A-Za-z][^>"']*(?:(?:"[^"]*"|'[^']*')[^>"']*)*>|&(?:#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);|[&<]|[\\w'’\\-]+|\\s+|[^\\s\\w<&]+"""''',
        "replacement": '''    r"""<!--[\\s\\S]*?-->|<[!/A-Za-z][^>"']*(?:"[^"]*"|'[^']*')*>|&(?:#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);|[&<]|[\\w'’\\-]+|\\s+|[^\\s\\w<&]+"""''',
        "test": "test_api_and_security.TestLiveServerAPIAndSecurity.test_diff_multi_attribute_html_tags_never_split",
    },
    {
        "name": "allow_non_dict_json_body",
        "file": "live_server.py",
        "target": '        if not isinstance(data, dict):\n            raise ValueError("json object required")',
        "replacement": "        pass",
        "test": "test_api_and_security.TestLiveServerAPIAndSecurity.test_comments_crud_persistence_and_error_contract",
    },
    {
        "name": "ignore_comment_occurrence",
        "file": "ui/text_index.js",
        "target": "  if (Number.isInteger(occurrence) && occurrence >= 0 && occurrence < matches.length) {\n    picked = occurrence;\n  }",
        "replacement": "  picked = 0;",
        "test": "test_workflows_and_oracles.TestWorkflowsAndOracles.test_duplicate_comment_anchors_preserve_occurrence",
    },
    {
        "name": "keep_empty_gap_between_pages",
        "file": "ui/pagination.js",
        "target": "        const prevEnd = slices[slices.length - 1].endY;\n        pageTop = Math.max(prevEnd, atom.top);",
        "replacement": "        const prevEnd = slices[slices.length - 1].endY;\n        pageTop = prevEnd;",
        "test": "test_pagination.TestLiveServerPagination.test_no_blank_pages_at_margin_boundaries",
    },
    {
        "name": "bypass_localhost_host_guard",
        "file": "live_server.py",
        "target": "    return hostname in ALLOWED_HOSTS",
        "replacement": "    return True",
        "test": "test_api_and_security.TestLiveServerAPIAndSecurity.test_localhost_host_origin_and_csrf_guards",
    },
    {
        "name": "break_ctrl_k_shortcut",
        "file": "ui/app.js",
        "target": '  if ((mod && (k === "k" || code === "KeyK")) || (e.ctrlKey && code === "Space")) {',
        "replacement": '  if (false) {',
        "test": "test_workflows_and_oracles.TestWorkflowsAndOracles.test_keyboard_shortcuts_across_shell_draft_materials_and_projects",
    },
    {
        "name": "disable_history_commit_jump",
        "file": "ui/history.js",
        "target": '  const shouldJump = Boolean(jumpToFirstDiff && nextMode === "diff");',
        "replacement": '  const shouldJump = false;',
        "test": "test_workflows_and_oracles.TestWorkflowsAndOracles.test_clicking_history_commit_jumps_to_diff_in_flow_and_pages_modes",
    },
    {
        "name": "leak_pages_mode_across_projects",
        "file": "ui/app.js",
        "target": "  state.pagesOn = getProjectPagesOn();\n  if (!state.pagesOn) setPageSettingsOpen(false);",
        "replacement": "  // mutated: leave previous project's pagesOn active",
        "test": "test_workflows_and_oracles.TestWorkflowsAndOracles.test_pages_mode_is_scoped_per_assignment",
    },
    {
        "name": "invert_already_dark_pdf_slides",
        "file": "ui/pdf-viewer.html",
        "target": '    if (medLum < 0.52 && p75Lum < 0.62) {\n      // Slide/page is ALREADY dark (e.g. black/charcoal/dark-slate slides): keep 100% original!\n      return "already-dark";\n    }',
        "replacement": "    // mutated: blindly invert already-dark slides too",
        "test": "test_workflows_and_oracles.TestWorkflowsAndOracles.test_pdf_smart_dark_preserves_dark_slides_and_photos",
    },
    {
        "name": "clip_pdf_page_border",
        "file": "ui/pdf-viewer.html",
        "target": "    border: 0;\n    box-shadow: 0 0 0 1px var(--line);",
        "replacement": "    border: 2px solid var(--line);",
        "test": "test_workflows_and_oracles.TestWorkflowsAndOracles.test_pdf_smart_dark_preserves_dark_slides_and_photos",
    },
]


def prepare_workspace(td_path: Path):
    shutil.copy2(ORIG_SERVER, td_path / "live_server.py")
    shutil.copytree(ORIG_UI, td_path / "ui")
    shutil.copytree(ORIG_TESTS, td_path / "tests")
    if (ROOT / "example").exists():
        shutil.copytree(ROOT / "example", td_path / "example")


def run_unittest(td_path: Path, test_id: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(td_path / "tests")
    return subprocess.run(
        [sys.executable, "-m", "unittest", test_id],
        cwd=str(td_path),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=90,
    )


def verify_baselines() -> bool:
    unique_tests = sorted({m["test"] for m in MUTANTS})
    print(f"Verifying {len(unique_tests)} unmodified baseline tests first...")
    with tempfile.TemporaryDirectory(prefix="mutation-baseline-") as td:
        td_path = Path(td)
        prepare_workspace(td_path)
        for test_id in unique_tests:
            proc = run_unittest(td_path, test_id)
            if proc.returncode != 0:
                print(f"[BASELINE FAILED] {test_id}")
                print(proc.stderr[-1500:])
                return False
            print(f"[BASELINE OK] {test_id}")
    return True


def run_mutant(m: dict) -> bool:
    rel_file = m["file"]
    orig_path = ROOT / rel_file
    src = orig_path.read_text(encoding="utf-8")
    cnt = src.count(m["target"])
    if cnt != 1:
        print(f"[ERROR] {m['name']} ({rel_file}): target matched {cnt} times")
        return False
    mutated = src.replace(m["target"], m["replacement"], 1)

    with tempfile.TemporaryDirectory(prefix=f"mutant-{m['name']}-") as td:
        td_path = Path(td)
        prepare_workspace(td_path)
        (td_path / rel_file).write_text(mutated, encoding="utf-8")
        proc = run_unittest(td_path, m["test"])
        killed = proc.returncode != 0
        # Distinguish assertion failure from syntax/import crash
        err_text = proc.stderr or ""
        infra_err = ("SyntaxError:" in err_text or "ModuleNotFoundError:" in err_text)
        if infra_err:
            print(f"[INFRA ERROR] {m['name']} ({rel_file}):\n{err_text[-800:]}")
            return False
        status = "KILLED" if killed else "SURVIVED"
        print(f"[{status}] {m['name']} ({rel_file} -> {m['test']})")
        return killed


def main() -> int:
    if not verify_baselines():
        print("\nAborting mutation run: unmodified baseline tests must pass first.")
        return 2

    print("\nRunning targeted mutants...")
    killed = 0
    for m in MUTANTS:
        if run_mutant(m):
            killed += 1
    total = len(MUTANTS)
    print(f"\nMutation score: {killed}/{total} ({killed * 100.0 / total:.1f}%)")
    return 0 if killed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
