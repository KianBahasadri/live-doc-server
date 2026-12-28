"""Unit, HTTP API, SSE reload, isolation, and path-containment tests."""

import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from support.server import SERVER_SCRIPT, running_server


def load_live_server_module():
    spec = importlib.util.spec_from_file_location("live_server_mod", SERVER_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def http_req(url: str, method: str = "GET", body: bytes | None = None, content_type: str = "application/json"):
    headers = {}
    if body is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace"), dict(resp.headers)
    except urllib.error.HTTPError as err:
        with err:
            return err.code, err.read().decode("utf-8", errors="replace"), dict(err.headers)


class TestLiveServerAPIAndSecurity(unittest.TestCase):
    def test_build_diff_html_unit(self):
        mod = load_live_server_module()
        prev = '<html><body><main class="document"><p>Hello <em>old</em> world.</p></main></body></html>'
        curr = '<html><body><main class="document"><p>Hello <strong>new</strong> world!</p><p>Added line.</p></main></body></html>'
        diff_html, stats = mod.build_diff_html(prev, curr)
        self.assertIn("__diff_del", diff_html)
        self.assertIn("__diff_add", diff_html)
        self.assertIn("Added line", diff_html)
        self.assertIsInstance(stats, str)
        self.assertTrue(len(stats) > 0)

        same_html, same_stats = mod.build_diff_html(curr, curr)
        self.assertNotIn("__diff_del", same_html)
        self.assertNotIn("__diff_add", same_html)
        self.assertIsInstance(same_stats, str)

        # Fallback when <main> is absent
        no_main_a = "<html><body><p>Alpha</p></body></html>"
        no_main_b = "<html><body><p>Beta</p></body></html>"
        res_nm, nm_stats = mod.build_diff_html(no_main_a, no_main_b)
        self.assertIn("Beta", res_nm)
        self.assertEqual(nm_stats, "Updated")

    def test_comments_crud_persistence_and_error_contract(self):
        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "draft"
            proj_dir.mkdir()
            (proj_dir / "index.html").write_text(
                '<!doctype html><html><body><main class="document"><p>Line one.</p></main></body></html>',
                encoding="utf-8",
            )
            comments_file = proj_dir / "comments.json"
            comments_file.write_text("[]", encoding="utf-8")

            with running_server(proj_dir) as (url, _port, _proc, _stderr):
                # Negative validation cases do not mutate state
                st, _body, _ = http_req(f"{url}/__comments", "POST", json.dumps({"content": "   "}).encode())
                self.assertEqual(st, 400)
                st, _body, _ = http_req(f"{url}/__comments", "POST", b"{bad json")
                self.assertEqual(st, 400)
                st, _body, _ = http_req(f"{url}/__comments", "POST", json.dumps([1, 2, 3]).encode())
                self.assertEqual(st, 400)
                st, _body, _ = http_req(f"{url}/__comments/does-not-exist/reply", "POST", json.dumps({"content": "hi"}).encode())
                self.assertEqual(st, 404)
                st, _body, _ = http_req(f"{url}/__comments/does-not-exist/resolve", "POST", b"{}")
                self.assertEqual(st, 404)
                st, _body, _ = http_req(f"{url}/__comments/does-not-exist", "DELETE")
                self.assertEqual(st, 404)
                self.assertEqual(json.loads(comments_file.read_text(encoding="utf-8")), [])

                # Create -> reply -> resolve -> reopen
                st, body, _ = http_req(
                    f"{url}/__comments",
                    "POST",
                    json.dumps({"author": "Tester", "quote": "Line one.", "content": "First comment"}).encode(),
                )
                self.assertEqual(st, 201)
                comments = json.loads(body)
                self.assertEqual(len(comments), 1)
                cid = comments[0]["id"]

                st, body, _ = http_req(
                    f"{url}/__comments/{cid}/reply",
                    "POST",
                    json.dumps({"author": "Reviewer", "content": "Reply one"}).encode(),
                )
                self.assertEqual(st, 200)
                self.assertEqual(len(json.loads(body)[0]["replies"]), 1)

                st, body, _ = http_req(f"{url}/__comments/{cid}/resolve", "POST", b"{}")
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(body)[0]["resolved"])

                st, body, _ = http_req(f"{url}/__comments/{cid}/resolve", "POST", b"{}")
                self.assertEqual(st, 200)
                self.assertFalse(json.loads(body)[0]["resolved"])

            # Restart server and verify persistence on disk & in rendered page
            with running_server(proj_dir) as (url, _port, _proc, _stderr):
                saved = json.loads(comments_file.read_text(encoding="utf-8"))
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0]["id"], cid)
                self.assertEqual(saved[0]["replies"][0]["content"], "Reply one")
                self.assertFalse(saved[0]["resolved"])

                st, page, _ = http_req(f"{url}/?rev=clean")
                self.assertEqual(st, 200)
                self.assertIn("First comment", page)
                self.assertIn("Reply one", page)

                # Delete
                st, body, _ = http_req(f"{url}/__comments/{cid}", "DELETE")
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(body), [])
                self.assertEqual(json.loads(comments_file.read_text(encoding="utf-8")), [])

    def test_project_api_and_material_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name, marker in (("alpha", "ALPHA_ONLY_TOKEN"), ("beta", "BETA_ONLY_TOKEN")):
                d = root / name
                (d / "materials").mkdir(parents=True)
                (d / "index.html").write_text(
                    f'<!doctype html><html><body><main class="document"><p>{marker}</p></main></body></html>',
                    encoding="utf-8",
                )
                (d / "comments.json").write_text("[]", encoding="utf-8")
                (d / "materials" / "notes.html").write_text(f"<html><body><p>MAT_{marker}</p></body></html>", encoding="utf-8")
                (d / "materials" / "tabs.json").write_text(
                    json.dumps([{"id": "notes", "title": "Notes", "file": "notes.html"}]),
                    encoding="utf-8",
                )
            cfg = root / "projects.json"
            cfg.write_text(
                json.dumps([
                    {"id": "alpha", "title": "Alpha", "path": "alpha"},
                    {"id": "beta", "title": "Beta", "path": "beta"},
                ]),
                encoding="utf-8",
            )
            with running_server(cfg) as (url, _port, _proc, _stderr):
                st, _b, _ = http_req(
                    f"{url}/p/alpha/__comments",
                    "POST",
                    json.dumps({"author": "A", "quote": "ALPHA", "content": "Alpha comment"}).encode(),
                )
                self.assertEqual(st, 201)
                alpha_c = json.loads((root / "alpha" / "comments.json").read_text(encoding="utf-8"))
                beta_c = json.loads((root / "beta" / "comments.json").read_text(encoding="utf-8"))
                self.assertEqual(len(alpha_c), 1)
                self.assertEqual(beta_c, [])

                st, alpha_mat, _ = http_req(f"{url}/p/alpha/materials/notes.html")
                self.assertEqual(st, 200)
                self.assertIn("MAT_ALPHA_ONLY_TOKEN", alpha_mat)
                self.assertNotIn("MAT_BETA_ONLY_TOKEN", alpha_mat)

                st, beta_mat, _ = http_req(f"{url}/p/beta/materials/notes.html")
                self.assertEqual(st, 200)
                self.assertIn("MAT_BETA_ONLY_TOKEN", beta_mat)
                self.assertNotIn("MAT_ALPHA_ONLY_TOKEN", beta_mat)

                st, beta_page, _ = http_req(f"{url}/p/beta/?rev=clean")
                self.assertEqual(st, 200)
                self.assertIn("BETA_ONLY_TOKEN", beta_page)
                self.assertNotIn("Alpha comment", beta_page)

    def test_static_and_material_path_containment(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            secret = root / "secret.html"
            secret.write_text("TOP_SECRET_OUTSIDE_PROJECT", encoding="utf-8")
            proj = root / "proj"
            (proj / "materials").mkdir(parents=True)
            (proj / "index.html").write_text(
                '<!doctype html><html><body><main class="document"><p>Safe.</p></main></body></html>',
                encoding="utf-8",
            )
            (proj / "comments.json").write_text("[]", encoding="utf-8")
            link_path = proj / "materials" / "escape.html"
            try:
                os.symlink(secret, link_path)
            except OSError:
                pass

            with running_server(proj) as (url, _port, _proc, _stderr):
                bad_paths = [
                    "/../secret.html",
                    "/%2e%2e/secret.html",
                    "/materials/../secret.html",
                    "/materials/%2e%2e/secret.html",
                    "/materials/../../secret.html",
                    "/materials/escape.html",
                    f"/__pdf_viewer?src={urllib.parse.quote('/materials/escape.html')}",
                ]
                for bad in bad_paths:
                    st, body, _ = http_req(f"{url}{bad}")
                    self.assertIn(st, (400, 403, 404), f"{bad} returned {st}")
                    self.assertNotIn("TOP_SECRET_OUTSIDE_PROJECT", body, f"{bad} leaked secret!")

    def test_sse_reload_and_revision_diff(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "live"
            proj.mkdir()
            draft = proj / "index.html"
            draft.write_text(
                '<!doctype html><html><body><main class="document"><p>Initial version text.</p></main></body></html>',
                encoding="utf-8",
            )
            (proj / "comments.json").write_text("[]", encoding="utf-8")

            with running_server(proj) as (url, _port, _proc, _stderr):
                events = []
                got_change = threading.Event()

                def read_sse():
                    try:
                        with urllib.request.urlopen(f"{url}/__events", timeout=6) as resp:
                            for raw in resp:
                                line = raw.decode("utf-8", errors="replace").strip()
                                if line.startswith("data:"):
                                    events.append(line)
                                    if len(events) >= 2:
                                        got_change.set()
                                        return
                    except Exception:
                        pass

                t = threading.Thread(target=read_sse, daemon=True)
                t.start()
                # Wait briefly for initial SSE event
                deadline = time.monotonic() + 2.0
                while not events and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertGreaterEqual(len(events), 1)

                # Modify draft on disk
                time.sleep(0.2)
                draft.write_text(
                    '<!doctype html><html><body><main class="document"><p>Updated version text.</p></main></body></html>',
                    encoding="utf-8",
                )
                self.assertTrue(got_change.wait(timeout=4.5), f"SSE did not emit update; events={events}")

                st, clean_html, _ = http_req(f"{url}/?rev=clean")
                self.assertEqual(st, 200)
                self.assertIn("Updated version text.", clean_html)
                self.assertNotIn("Initial version text.</del>", clean_html)

                st, diff_page, _ = http_req(f"{url}/")
                self.assertEqual(st, 200)
                self.assertIn("Updated", diff_page)
                self.assertIn("__diff_", diff_page)


if __name__ == "__main__":
    unittest.main()
