"""Unit, HTTP API, security, SSE reload, isolation, diff fidelity, and path-containment tests."""

import concurrent.futures
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from support.server import ROOT_DIR, SERVER_SCRIPT, find_free_port, running_server


def load_live_server_module():
    spec = importlib.util.spec_from_file_location("live_server_mod", SERVER_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def http_req(
    url: str,
    method: str = "GET",
    body: bytes | None = None,
    content_type: str = "application/json",
    extra_headers: dict | None = None,
):
    headers = {}
    if body is not None and content_type:
        headers["Content-Type"] = content_type
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace"), dict(resp.headers)
    except urllib.error.HTTPError as err:
        with err:
            return err.code, err.read().decode("utf-8", errors="replace"), dict(err.headers)


class VisibleTextParser(HTMLParser):
    """Extracts live visible text while ignoring <del class='__diff_del'>, <script>, and <style>."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        cls = dict(attrs).get("class", "")
        if self.skip_depth > 0 or t in ("script", "style") or (t == "del" and "__diff_del" in cls.split()):
            if t not in ("br", "hr", "img", "meta", "link"):
                self.skip_depth += 1

    def handle_endtag(self, tag):
        t = tag.lower()
        if self.skip_depth > 0 and t not in ("br", "hr", "img", "meta", "link"):
            self.skip_depth -= 1

    def handle_data(self, data):
        if self.skip_depth == 0:
            self.parts.append(data)


def visible_text_of_main(doc_html: str) -> str:
    m = re.search(r"<main[^>]*>(.*?)</main>", doc_html, re.S | re.I)
    assert m is not None, "missing <main>"
    p = VisibleTextParser()
    p.feed(m.group(1))
    return "".join(p.parts).strip()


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

    def test_diff_html_entities_preserved(self):
        mod = load_live_server_module()
        prev = '<html><body><main class="document"><p>a &amp; b</p></main></body></html>'
        curr = '<html><body><main class="document"><p>a &lt; b</p></main></body></html>'
        diff_html, _summary = mod.build_diff_html(prev, curr)
        m = re.search(r"<main[^>]*>(.*?)</main>", diff_html, re.S)
        self.assertIsNotNone(m)
        self.assertEqual(visible_text_of_main(diff_html), "a < b")
        self.assertIn('<ins class="__diff_add">&lt;</ins>', m.group(1))
        self.assertIn('<del class="__diff_del">&amp;</del>', m.group(1))

    def test_diff_special_tokens_and_raw_blocks(self):
        mod = load_live_server_module()
        prev = (
            '<html><body><main class="document">'
            '<style>.x { color: red; }</style>'
            '<p>AT&T old A & B &#X41; 2 < 3 café <a title="x > y">link</a></p>'
            '<script>const a = 1 < 2;</script>'
            '</main></body></html>'
        )
        curr = (
            '<html><body><main class="document">'
            '<style>.x { color: blue; }</style>'
            '<p>AT&T new A & B &#X42; 2 < 5 café <a title="x > z">link</a></p>'
            '<script>const a = 3 < 4;</script>'
            '</main></body></html>'
        )
        diff_html, _ = mod.build_diff_html(prev, curr)
        # Never wrap raw <style>/<script> or HTML tags inside <ins>/<del>
        self.assertNotIn('<ins class="__diff_add"><style', diff_html)
        self.assertNotIn('<del class="__diff_del"><style', diff_html)
        self.assertNotIn('<ins class="__diff_add"><script', diff_html)
        self.assertNotIn('<ins class="__diff_add"><a ', diff_html)
        self.assertEqual(visible_text_of_main(diff_html), visible_text_of_main(curr))

    def test_diff_multi_attribute_html_tags_never_split(self):
        mod = load_live_server_module()
        tag_multi = '<section data-limit-label="Summary" data-limit-exclude="h2" data-word-min="200" data-word-max="300">'
        tag_quotes = '<div class="box" data-expr="a > b" data-alt=\'c > d\' data-end="ok">'
        tag_multiline = '<article\n  id="part-1"\n  data-role="body"\n  data-count="42">'
        for tag in (tag_multi, tag_quotes, tag_multiline):
            toks = mod.tokenize_html(f"{tag}<p>Body</p>")
            self.assertEqual(toks[0], tag, f"Multi-attribute tag was split: {toks!r}")
            self.assertTrue(mod.is_html_tag_token(toks[0]))

        prev = (
            '<html><body><main class="document">'
            '<section data-limit-label="Summary" data-word-min="200" data-word-max="300">'
            '<h2>Notes</h2><p>Initial draft text.</p></section>'
            '<div class="box" data-expr="a > b" data-alt=\'x > y\'>Old</div>'
            '</main></body></html>'
        )
        curr = (
            '<html><body><main class="document">'
            f'{tag_multi}'
            '<h2>Summary</h2><p>Revised draft text.</p></section>'
            f'{tag_quotes}New</div>'
            '</main></body></html>'
        )
        diff_html, _ = mod.build_diff_html(prev, curr)
        self.assertIn(tag_multi, diff_html)
        self.assertIn(tag_quotes, diff_html)
        # Never leak raw tag attributes into visible text or wrap attributes in <ins>/<del>
        vis = visible_text_of_main(diff_html)
        self.assertEqual(vis, visible_text_of_main(curr))
        for leaked in ("data-limit-exclude", "data-word-min", "data-word-max", "data-expr", "data-alt"):
            self.assertNotIn(leaked, vis)
        self.assertNotIn('<ins class="__diff_add">data-', diff_html)
        self.assertNotIn('<del class="__diff_del">data-', diff_html)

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

                # Create -> reply -> resolve -> reopen (with monotonic X-Comments-Version)
                st, body, hdrs1 = http_req(
                    f"{url}/__comments",
                    "POST",
                    json.dumps({"author": "Tester", "quote": "Line one.", "content": "First comment"}).encode(),
                )
                self.assertEqual(st, 201)
                v1 = int(hdrs1["X-Comments-Version"])
                comments = json.loads(body)
                self.assertEqual(len(comments), 1)
                cid = comments[0]["id"]

                st, body, hdrs2 = http_req(
                    f"{url}/__comments/{cid}/reply",
                    "POST",
                    json.dumps({"author": "Reviewer", "content": "Reply one"}).encode(),
                )
                self.assertEqual(st, 200)
                v2 = int(hdrs2["X-Comments-Version"])
                self.assertGreater(v2, v1)
                self.assertEqual(len(json.loads(body)[0]["replies"]), 1)

                st, body, hdrs3 = http_req(f"{url}/__comments/{cid}/resolve", "POST", b"{}")
                self.assertEqual(st, 200)
                self.assertGreater(int(hdrs3["X-Comments-Version"]), v2)
                self.assertTrue(json.loads(body)[0]["resolved"])

                st, body, _ = http_req(f"{url}/__comments/{cid}/resolve", "POST", b"{}")
                self.assertEqual(st, 200)
                self.assertFalse(json.loads(body)[0]["resolved"])

            # Restart server and verify persistence on disk & in /__api/state + /__comments
            with running_server(proj_dir) as (url, _port, _proc, _stderr):
                saved = json.loads(comments_file.read_text(encoding="utf-8"))
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0]["id"], cid)
                self.assertEqual(saved[0]["replies"][0]["content"], "Reply one")
                self.assertFalse(saved[0]["resolved"])

                st, state_raw, _ = http_req(f"{url}/__api/state")
                self.assertEqual(st, 200)
                state_obj = json.loads(state_raw)
                self.assertEqual(state_obj["comments"][0]["content"], "First comment")
                self.assertEqual(state_obj["comments"][0]["replies"][0]["content"], "Reply one")

                # Delete
                st, body, _ = http_req(f"{url}/__comments/{cid}", "DELETE")
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(body), [])
                self.assertEqual(json.loads(comments_file.read_text(encoding="utf-8")), [])

    def test_localhost_host_origin_and_csrf_guards(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "sec"
            proj.mkdir()
            (proj / "index.html").write_text("<html><body><main><p>Hi</p></main></body></html>", encoding="utf-8")
            (proj / "comments.json").write_text("[]", encoding="utf-8")

            with running_server(proj) as (url, port, _proc, _stderr):
                # DNS rebinding Host guard -> 403
                st, _, _ = http_req(f"{url}/__api/state", extra_headers={"Host": f"evil.example:{port}"})
                self.assertEqual(st, 403)

                # Cross-origin Origin on POST -> 403
                st, _, _ = http_req(
                    f"{url}/__comments",
                    "POST",
                    json.dumps({"content": "csrf"}).encode(),
                    extra_headers={"Origin": "https://evil.example"},
                )
                self.assertEqual(st, 403)

                # Cross-origin Origin on DELETE -> 403
                st, _, _ = http_req(
                    f"{url}/__comments/c-123",
                    "DELETE",
                    extra_headers={"Origin": "https://evil.example"},
                )
                self.assertEqual(st, 403)

                # Non-JSON Content-Type on POST -> 415
                st, _, _ = http_req(
                    f"{url}/__comments",
                    "POST",
                    b'{"content":"csrf"}',
                    content_type="text/plain",
                )
                self.assertEqual(st, 415)

                # Strict /__ui/ allowlist blocks unknown names and traversal
                for bad_ui in ("/__ui/unknown.js", "/__ui/../live_server.py", "/__ui/%2e%2e/live_server.py"):
                    st, _, _ = http_req(f"{url}{bad_ui}")
                    self.assertEqual(st, 404, bad_ui)

    def test_comments_conflict_on_corrupted_disk_file(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "conflict"
            proj.mkdir()
            (proj / "index.html").write_text("<html><body><main><p>Doc</p></main></body></html>", encoding="utf-8")
            cfile = proj / "comments.json"
            cfile.write_text("[]", encoding="utf-8")

            with running_server(proj) as (url, _port, _proc, _stderr):
                st, _, _ = http_req(f"{url}/__comments", "POST", json.dumps({"content": "Initial"}).encode())
                self.assertEqual(st, 201)

                # External editor corrupts comments.json on disk
                cfile.write_text("{broken json", encoding="utf-8")
                # GET keeps last-known-good in memory without crashing
                st, raw, _ = http_req(f"{url}/__comments")
                self.assertEqual(st, 200)
                self.assertEqual(len(json.loads(raw)), 1)

                # POST refuses to clobber user's broken file -> 409
                st, _, _ = http_req(f"{url}/__comments", "POST", json.dumps({"content": "Overwrite?"}).encode())
                self.assertEqual(st, 409)
                self.assertEqual(cfile.read_text(encoding="utf-8"), "{broken json")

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

                st, beta_doc, _ = http_req(f"{url}/p/beta/__doc?rev=clean&view=clean")
                self.assertEqual(st, 200)
                self.assertIn("BETA_ONLY_TOKEN", beta_doc)
                self.assertNotIn("ALPHA_ONLY_TOKEN", beta_doc)

                st, beta_state_raw, _ = http_req(f"{url}/p/beta/__api/state")
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(beta_state_raw)["comments"], [])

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
                                    events.append(json.loads(line[5:].strip()))
                                    if len(events) >= 2:
                                        got_change.set()
                                        return
                    except Exception:
                        pass

                t = threading.Thread(target=read_sse, daemon=True)
                t.start()
                deadline = time.monotonic() + 2.0
                while not events and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertGreaterEqual(len(events), 1)
                self.assertIn("doc", events[0])
                self.assertIn("comments", events[0])

                # Modify draft on disk -> typed doc version increments, boot stays identical
                time.sleep(0.2)
                draft.write_text(
                    '<!doctype html><html><body><main class="document"><p>Updated version text.</p></main></body></html>',
                    encoding="utf-8",
                )
                self.assertTrue(got_change.wait(timeout=4.5), f"SSE did not emit update; events={events}")
                self.assertEqual(events[0]["boot"], events[1]["boot"])
                self.assertGreater(events[1]["doc"], events[0]["doc"])

                st, clean_html, hdrs = http_req(f"{url}/__doc?rev=clean&view=clean")
                self.assertEqual(st, 200)
                self.assertTrue(hdrs.get("X-Doc-Snapshot-Id"))
                self.assertIn("Updated version text.", clean_html)
                self.assertNotIn("Initial version text.</del>", clean_html)

                st, diff_doc, _ = http_req(f"{url}/__doc?rev=latest&view=diff")
                self.assertEqual(st, 200)
                m = re.search(r"<main[^>]*>(.*?)</main>", diff_doc, re.S)
                self.assertIsNotNone(m)
                main_html = m.group(1)
                self.assertIn('<ins class="__diff_add">', main_html)
                self.assertIn('<del class="__diff_del">', main_html)
                self.assertIn("Updated", main_html)
                self.assertIn("Initial", main_html)

    def test_git_history_persistence_and_concurrent_comments(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "hist"
            proj.mkdir()
            draft = proj / "index.html"
            v1 = '<!doctype html><html><body><main class="document"><p>Version one text.</p></main></body></html>'
            v2 = '<!doctype html><html><body><main class="document"><p>Version two text.</p></main></body></html>'
            draft.write_text(v1, encoding="utf-8")
            comments_file = proj / "comments.json"
            comments_file.write_text("[]", encoding="utf-8")

            with running_server(proj) as (url, _port, _proc, _stderr):
                time.sleep(0.25)
                # Write identical content -> should not create a duplicate diff
                draft.write_text(v1, encoding="utf-8")
                time.sleep(0.25)
                draft.write_text(v2, encoding="utf-8")
                time.sleep(0.35)
                st, doc_v2, _ = http_req(f"{url}/__doc?rev=latest&view=diff")
                self.assertEqual(st, 200)
                m = re.search(r"<main[^>]*>(.*?)</main>", doc_v2, re.S)
                self.assertIsNotNone(m)
                self.assertIn("two", m.group(1))
                self.assertIn("one", m.group(1))

                # 8 concurrent threaded comment POSTs all persist cleanly
                def post_one(i: int):
                    return http_req(
                        f"{url}/__comments",
                        "POST",
                        json.dumps({"author": f"U{i}", "quote": "Version", "content": f"Concurrent {i}"}).encode(),
                    )[0]

                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                    codes = list(ex.map(post_one, range(8)))
                self.assertEqual(codes, [201] * 8)
                saved = json.loads(comments_file.read_text(encoding="utf-8"))
                self.assertEqual(len(saved), 8)
                self.assertEqual({c["content"] for c in saved}, {f"Concurrent {i}" for i in range(8)})

            # Restart preserves both Git history and all 8 comments
            with running_server(proj) as (url, _port, _proc, _stderr):
                st, clean_doc, _ = http_req(f"{url}/__doc?rev=clean&view=clean")
                self.assertEqual(st, 200)
                self.assertIn("Version two text.", clean_doc)
                st, state_raw, _ = http_req(f"{url}/__api/state")
                self.assertEqual(st, 200)
                state_obj = json.loads(state_raw)
                contents = {c["content"] for c in state_obj["comments"]}
                for i in range(8):
                    self.assertIn(f"Concurrent {i}", contents)

            # Malformed external comments.json does not crash server on boot
            comments_file.write_text("{corrupt json", encoding="utf-8")
            with running_server(proj) as (url, _port, _proc, _stderr):
                st, _body, _ = http_req(f"{url}/__api/state")
                self.assertEqual(st, 200)

    def test_export_markdown_and_ancestor_git_guard(self):
        with tempfile.TemporaryDirectory() as td:
            parent_repo = Path(td) / "parent_repo"
            parent_repo.mkdir()
            subprocess.run(["git", "-C", str(parent_repo), "init"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            nested = parent_repo / "subproj"
            nested.mkdir()
            (nested / "index.html").write_text(
                '<!doctype html><html><body><main class="document"><h1>Title</h1><p>Hello <strong>world</strong>.</p></main></body></html>',
                encoding="utf-8",
            )
            (nested / "comments.json").write_text("[]", encoding="utf-8")

            with running_server(nested) as (url, _port, _proc, _stderr):
                st, state_raw, _ = http_req(f"{url}/__api/state")
                self.assertEqual(st, 200)
                state_obj = json.loads(state_raw)
                self.assertFalse(state_obj["gitEnabled"])
                self.assertEqual(len(state_obj["history"]), 1)
                self.assertTrue(state_obj["history"][0]["snapshotId"].startswith("snap-0-"))

                # Git export returns 404 when git is disabled
                st, _, _ = http_req(f"{url}/__export.git.zip")
                self.assertEqual(st, 404)

                # Markdown export succeeds cleanly
                st, md, _ = http_req(f"{url}/__export.md")
                self.assertEqual(st, 200)
                self.assertIn("# Title", md)
                self.assertIn("Hello **world**.", md)

    def test_self_restart_syntax_guard_and_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv_copy = root / "live_server.py"
            orig_src = SERVER_SCRIPT.read_text(encoding="utf-8")
            srv_copy.write_text(orig_src, encoding="utf-8")
            shutil.copytree(ROOT_DIR / "ui", root / "ui")
            proj = root / "doc"
            proj.mkdir()
            (proj / "index.html").write_text(
                '<!doctype html><html><body><main class="document"><p>Alive.</p></main></body></html>',
                encoding="utf-8",
            )
            (proj / "comments.json").write_text("[]", encoding="utf-8")

            port = find_free_port()
            url = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, str(srv_copy), str(proj), "--port", str(port)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            try:
                deadline = time.monotonic() + 5.0
                boot1 = None
                while time.monotonic() < deadline:
                    try:
                        st, raw, _ = http_req(f"{url}/__api/state")
                        if st == 200:
                            boot1 = json.loads(raw)["versions"]["boot"]
                            break
                    except Exception:
                        time.sleep(0.05)
                self.assertIsNotNone(boot1)

                # Inject syntax error -> server keeps serving 200 without crashing
                time.sleep(0.15)
                srv_copy.write_text(orig_src + "\ndef broken(:\n", encoding="utf-8")
                time.sleep(0.6)
                st_bad, raw_bad, _ = http_req(f"{url}/__api/state")
                self.assertEqual(st_bad, 200)
                self.assertEqual(json.loads(raw_bad)["versions"]["boot"], boot1)
                self.assertIsNone(proc.poll())

                # Restore valid source -> server restarts cleanly with a fresh UUID boot id!
                time.sleep(0.15)
                srv_copy.write_text(orig_src + "\n# reload marker\n", encoding="utf-8")
                boot2 = boot1
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    try:
                        st_ok, raw_ok, _ = http_req(f"{url}/__api/state")
                        if st_ok == 200:
                            boot2 = json.loads(raw_ok)["versions"]["boot"]
                            if boot2 != boot1:
                                break
                    except Exception:
                        pass
                    time.sleep(0.1)
                self.assertNotEqual(boot2, boot1, "Expected new UUID boot id after os.execv restart")
                st_doc, doc_ok, _ = http_req(f"{url}/__doc?rev=clean&view=clean")
                self.assertEqual(st_doc, 200)
                self.assertIn("Alive.", doc_ok)
                self.assertIsNone(proc.poll())
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                if proc.stderr:
                    proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
