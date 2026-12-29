#!/usr/bin/env python3
"""Mutation testing harness for live-doc-server.

Applies 6 targeted realistic defects to disposable copies of live_server.py
and verifies that our test suite kills EVERY mutant (6/6 = 100%).
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ORIG_SERVER = ROOT / "live_server.py"
ORIG_TESTS = ROOT / "tests"

MUTANTS = [
    {
        "name": "disable_generic_div_recursion",
        "target": '    const SKIP_RECURSE_TAGS = new Set(["P", "LI", "DT", "DD", "H1", "H2", "H3", "H4", "H5", "H6", "PRE", "CODE", "IMG", "SVG", "CANVAS", "VIDEO", "AUDIO", "IFRAME", "HR", "BR", "TR", "TD", "TH"]);',
        "replacement": '    const SKIP_RECURSE_TAGS = new Set(["DIV", "P", "LI", "DT", "DD", "H1", "H2", "H3", "H4", "H5", "H6", "PRE", "CODE", "IMG", "SVG", "CANVAS", "VIDEO", "AUDIO", "IFRAME", "HR", "BR", "TR", "TD", "TH"]);',
        "test": "test_pagination.TestLiveServerPagination.test_pages_nested_div_preserves_all_content",
    },
    {
        "name": "cap_paged_zoom_at_100pct",
        "target": "    return fit * (currentZoom / 100);",
        "replacement": "    return Math.min(currentZoom / 100, fit);",
        "test": "test_pagination.TestLiveServerPagination.test_pages_relayout_and_multisheet_word_limits",
    },
    {
        "name": "word_limit_off_by_one",
        "target": '    if (max > 0 && n > max) status = "over";',
        "replacement": '    if (max > 0 && n >= max) status = "over";',
        "test": "test_workflows_and_oracles.TestWorkflowsAndOracles.test_word_count_accuracy_and_boundaries",
    },
    {
        "name": "break_html_entity_diff_tokenizer",
        "target": r'''    return re.findall(r"<[^>]+>|&(?:#[0-9]+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);|[A-Za-z0-9'’\-]+|\s+|[^\sA-Za-z0-9<&]+", fragment)''',
        "replacement": r'''    return re.findall(r"<[^>]+>|[A-Za-z0-9'’\-]+|\s+|[^\sA-Za-z0-9<]+", fragment)''',
        "test": "test_api_and_security.TestLiveServerAPIAndSecurity.test_diff_html_entities_preserved",
    },
    {
        "name": "allow_non_dict_json_body",
        "target": """        if not isinstance(data, dict):
            raise ValueError("json object required")""",
        "replacement": "        pass",
        "test": "test_api_and_security.TestLiveServerAPIAndSecurity.test_comments_crud_persistence_and_error_contract",
    },
    {
        "name": "ignore_comment_occurrence",
        "target": "    const desiredOcc = Number.isInteger(comment.occurrence) && comment.occurrence >= 0 ? comment.occurrence : 0;",
        "replacement": "    const desiredOcc = 0;",
        "test": "test_workflows_and_oracles.TestWorkflowsAndOracles.test_duplicate_comment_anchors_preserve_occurrence",
    },
    {
        "name": "unclamped_page_cut_slop",
        "target": "      let cutY = Math.min(rawMid, pageTop + cap);",
        "replacement": "      let cutY = Math.min(rawMid, pageTop + cap + 4);",
        "test": "test_pagination.TestLiveServerPagination.test_no_blank_pages_at_margin_boundaries",
    },
]


def run_mutant(m: dict, src: str) -> bool:
    cnt = src.count(m["target"])
    if cnt != 1:
        print(f"[ERROR] {m['name']}: target matched {cnt} times")
        return False
    mutated = src.replace(m["target"], m["replacement"], 1)
    with tempfile.TemporaryDirectory(prefix=f"mutant-{m['name']}-") as td:
        td_path = Path(td)
        (td_path / "live_server.py").write_text(mutated, encoding="utf-8")
        shutil.copytree(ORIG_TESTS, td_path / "tests")
        if (ROOT / "example").exists():
            shutil.copytree(ROOT / "example", td_path / "example")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(td_path / "tests")
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", m["test"]],
            cwd=str(td_path),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
        killed = proc.returncode != 0
        status = "KILLED" if killed else "SURVIVED"
        print(f"[{status}] {m['name']} ({m['test']})")
        return killed


def main() -> int:
    src = ORIG_SERVER.read_text(encoding="utf-8")
    killed = 0
    for m in MUTANTS:
        if run_mutant(m, src):
            killed += 1
    total = len(MUTANTS)
    print(f"\nMutation score: {killed}/{total} ({killed * 100.0 / total:.1f}%)")
    return 0 if killed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
