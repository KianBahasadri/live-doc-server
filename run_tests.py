#!/usr/bin/env python3
"""Strict test runner for live-doc-server.

Discovers tests under ./tests, enforces minimum test count, and optionally
fails on any skipped test (e.g. missing Chromium or poppler-utils).
"""

import argparse
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TESTS_DIR = ROOT / "tests"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run live-doc-server test suite")
    parser.add_argument("--require-browser", action="store_true", help="Fail if any test is skipped")
    parser.add_argument("--min-tests", type=int, default=35, help="Minimum expected test count")
    parser.add_argument("-q", "--quiet", action="store_true", help="Less verbose output")
    args = parser.parse_args()

    sys.path.insert(0, str(TESTS_DIR))
    loader = unittest.TestLoader()
    suite = loader.discover(start_dir=str(TESTS_DIR), top_level_dir=str(TESTS_DIR))
    runner = unittest.TextTestRunner(verbosity=1 if args.quiet else 2)
    result = runner.run(suite)

    if result.testsRun < args.min_tests:
        print(
            f"ERROR: Only {result.testsRun} tests discovered/run (expected >= {args.min_tests})",
            file=sys.stderr,
        )
        return 2
    if args.require_browser and result.skipped:
        print(f"ERROR: Unexpected skipped tests: {result.skipped}", file=sys.stderr)
        return 3
    if not result.wasSuccessful():
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
