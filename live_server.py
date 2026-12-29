#!/usr/bin/env python3
"""Live-reload HTML document previewer and review workbench.

Zero-dependency Python 3 standard-library server with static ES-module UI under ./ui/.

Usage:
    python3 live_server.py ./example
    PORT=8765 python3 live_server.py /path/to/your-draft --author "Author"
    python3 live_server.py --projects /path/to/projects.json --port 8765
"""

import argparse
import difflib
import hashlib
import html
import html.parser
import http.server
import json
import math
import mimetypes
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
UI_DIR = BASE_DIR / "ui"
SCRIPT_PATH = Path(__file__).resolve()
SCRIPT_MTIME = SCRIPT_PATH.stat().st_mtime_ns
BOOT_ID = uuid.uuid4().hex

PORT = int(os.environ.get("PORT", "8765"))
DEFAULT_AUTHOR = os.environ.get("LIVE_DOC_AUTHOR", "Author")

LOCK = threading.Lock()
COND = threading.Condition(LOCK)
HTTPD = None
RESTART_EVENT = threading.Event()

PROJECTS_CONFIG_FILE: Path | None = None
PROJECTS_CONFIG_MTIME: int = 0
PROJECTS_HASH: str = "single"
SHELL_HASH: str = ""
MULTI_PROJECT_MODE: bool = False
PROJECTS: list = []
PROJECTS_BY_ID: dict = {}

UI_ALLOWLIST = {
    "shell.html": "text/html; charset=utf-8",
    "shell.css": "text/css; charset=utf-8",
    "document.css": "text/css; charset=utf-8",
    "pdf-viewer.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "store.js": "text/javascript; charset=utf-8",
    "zoom.js": "text/javascript; charset=utf-8",
    "document.js": "text/javascript; charset=utf-8",
    "pagination.js": "text/javascript; charset=utf-8",
    "text_index.js": "text/javascript; charset=utf-8",
    "comments.js": "text/javascript; charset=utf-8",
    "history.js": "text/javascript; charset=utf-8",
    "materials.js": "text/javascript; charset=utf-8",
}

PRINT_CONFIG = {
    "papers": {
        "letter": {"label": "US Letter (8.5 x 11 in)", "css": "letter", "w": 816, "h": 1056},
        "a4": {"label": "A4 (210 x 297 mm)", "css": "a4", "w": 794, "h": 1123},
    },
    "fonts": {
        "default": {"label": "Document default", "stack": None},
        "times": {"label": "Times New Roman", "stack": '"Times New Roman", Times, serif'},
        "georgia": {"label": "Georgia", "stack": 'Georgia, "Times New Roman", serif'},
        "garamond": {"label": "EB Garamond / Garamond", "stack": '"EB Garamond", Garamond, Georgia, serif'},
        "arial": {"label": "Arial", "stack": "Arial, Helvetica, sans-serif"},
        "helvetica": {"label": "Helvetica", "stack": '"Helvetica Neue", Helvetica, Arial, sans-serif'},
        "system": {
            "label": "System Sans (IBM Plex Sans)",
            "stack": '"IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
        },
    },
    "uiLimits": {
        "size": {"min": 8.5, "max": 15.0, "step": 0.5},
        "line": {"min": 1.0, "max": 2.2, "step": 0.05},
        "margin": {"min": 0.4, "max": 1.5, "step": 0.05},
    },
    "apiLimits": {
        "size": {"min": 6.0, "max": 24.0},
        "line": {"min": 0.8, "max": 3.0},
        "margin": {"min": 0.2, "max": 2.5},
    },
    "defaults": {"paper": "letter", "font": "default", "size": None, "line": None, "margin": 1.0},
}

SITE_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    "<style>"
    "rect{fill:#172027}g{stroke:#f3f6f5}"
    "@media(prefers-color-scheme:dark){rect{fill:#151d21;stroke:#3a4a51;stroke-width:1.5}g{stroke:#62c8d8}}"
    "</style>"
    '<rect x="1" y="1" width="30" height="30" rx="7"/>'
    '<g transform="translate(6 6) scale(0.8333)" fill="none" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M13 21h8"/>'
    '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/>'
    "</g></svg>"
)

LUCIDE_TAB_ICONS = {
    "file-text",
    "pen-line",
    "folder",
    "book-open",
    "calendar",
    "clipboard-check",
    "scissors",
    "presentation",
    "message-square-text",
    "scroll-text",
    "layers",
    "file-code",
    "video",
    "list-checks",
    "mail",
}


class CommentConflictError(Exception):
    """Raised when comments.json on disk is externally corrupted during a mutation."""


def compute_ui_hash() -> str:
    h = hashlib.sha256()
    if UI_DIR.is_dir():
        for name in sorted(UI_ALLOWLIST):
            p = UI_DIR / name
            if p.is_file():
                try:
                    data = p.read_bytes()
                    h.update(name.encode("utf-8"))
                    h.update(b"\0")
                    h.update(data)
                    h.update(b"\0")
                except OSError:
                    pass
    return h.hexdigest()[:16]


def pick_tab_icon(
    title: str,
    tab_id: str,
    filename: str,
    explicit_icon: str | None = None,
    default_icon: str = "file-text",
) -> str:
    if explicit_icon:
        cleaned = str(explicit_icon).strip().lower()
        if cleaned in LUCIDE_TAB_ICONS:
            return cleaned
    hay = f"{title} {tab_id} {filename}".lower()
    if any(k in hay for k in ("rubric", "checklist", "criteria", "grade")):
        return "clipboard-check"
    if any(k in hay for k in ("schedule", "calendar", "timeline", "deadline")):
        return "calendar"
    if any(k in hay for k in ("feedback", "comment", "review", "note")):
        return "message-square-text"
    if any(k in hay for k in ("transcript", "video", "talk", "bts", "film", "recording")):
        return "video"
    if any(k in hay for k in ("slide", "deck", "lecture", "presentation")):
        return "presentation"
    if any(k in hay for k in ("abridg", "cut", "edit")):
        return "scissors"
    if any(k in hay for k in ("email", "mail", "participation")):
        return "mail"
    if any(k in hay for k in ("syllabus", "book", "reading", "play", "chapter")):
        return "book-open"
    if any(k in hay for k in ("script", "prose", "essay", "paper", "draft", "sample")):
        return "scroll-text"
    if filename.lower().endswith((".html", ".htm")) and "transcript" not in hay:
        return "file-code"
    return default_icon


def _parse_clamped_float(val, lo: float, hi: float, default):
    if val is None or val == "":
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return max(lo, min(hi, num))


def normalize_print_prefs(raw: dict | None, mode: str = "api") -> dict:
    defaults = PRINT_CONFIG["defaults"]
    if not isinstance(raw, dict):
        return dict(defaults)
    limits = PRINT_CONFIG["uiLimits"] if mode == "ui" else PRINT_CONFIG["apiLimits"]
    paper = str(raw.get("paper") or defaults["paper"]).strip().lower()
    if paper not in PRINT_CONFIG["papers"]:
        paper = defaults["paper"]
    font = str(raw.get("font") or defaults["font"]).strip().lower()
    if font not in PRINT_CONFIG["fonts"]:
        font = defaults["font"]
    size = _parse_clamped_float(raw.get("size"), limits["size"]["min"], limits["size"]["max"], None)
    line = _parse_clamped_float(raw.get("line"), limits["line"]["min"], limits["line"]["max"], None)
    margin = _parse_clamped_float(
        raw.get("margin"), limits["margin"]["min"], limits["margin"]["max"], defaults["margin"]
    )
    return {"paper": paper, "font": font, "size": size, "line": line, "margin": margin}


def build_print_css(prefs: dict, include_overrides: bool = True) -> str:
    p = normalize_print_prefs(prefs, mode="api")
    paper_css = PRINT_CONFIG["papers"][p["paper"]]["css"]
    margin_in = p["margin"]
    rules = [
        f"@page {{ size: {paper_css}; margin: {margin_in:.2f}in; }}",
        "@media print { html, body { margin: 0; padding: 0; background: #ffffff; color: #111827; box-sizing: border-box; } "
        "main.document, main { max-width: none; margin: 0; padding: 0; border: 0; box-shadow: none; background: #ffffff; } "
        "hr.page-break { break-after: page; page-break-after: always; border: 0; height: 0; margin: 0; visibility: hidden; } }",
    ]
    if include_overrides:
        override_decls = []
        stack = PRINT_CONFIG["fonts"][p["font"]]["stack"]
        if stack:
            override_decls.append(f"font-family: {stack} !important;")
        if p["size"] is not None:
            override_decls.append(f"font-size: {p['size']:.2f}pt !important;")
        if p["line"] is not None:
            override_decls.append(f"line-height: {p['line']:.2f} !important;")
        if override_decls:
            body_css = " ".join(override_decls)
            rules.append(f"body, main, main.document, main p, main li, main blockquote, main td, main th {{ {body_css} }}")
    return "\n".join(rules)


# HTML tokenizer & diff engine (skipping <script>/<style>, preserving entities, bare < and &, and quoted > in tags)
RAW_BLOCK_RE = re.compile(r"(<(?:script|style)\b[^>]*>.*?</(?:script|style)\s*>)", re.I | re.S)
TAG_OR_TOKEN_RE = re.compile(
    r"""<!--[\s\S]*?-->|<[!/A-Za-z][^>"']*(?:(?:"[^"]*"|'[^']*')[^>"']*)*>|&(?:#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);|[&<]|[\w'’\-]+|\s+|[^\s\w<&]+"""
)


def is_html_tag_token(tok: str) -> bool:
    if len(tok) < 3 or not tok.startswith("<") or not tok.endswith(">"):
        return False
    return tok[1].isalpha() or tok[1] in ("/", "!")


def tokenize_html(fragment: str) -> list[str]:
    tokens: list[str] = []
    pos = 0
    for m in RAW_BLOCK_RE.finditer(fragment):
        if m.start() > pos:
            tokens.extend(TAG_OR_TOKEN_RE.findall(fragment[pos : m.start()]))
        tokens.append(m.group(0))
        pos = m.end()
    if pos < len(fragment):
        tokens.extend(TAG_OR_TOKEN_RE.findall(fragment[pos:]))
    return tokens


def wrap_contiguous(tokens: list[str], tag_name: str, cls: str) -> str:
    out: list[str] = []
    buf: list[str] = []

    def flush():
        if not buf:
            return
        chunk = "".join(buf)
        if chunk.strip():
            out.append(f'<{tag_name} class="{cls}">{chunk}</{tag_name}>')
        else:
            out.append(chunk)
        buf.clear()

    for tok in tokens:
        if is_html_tag_token(tok):
            flush()
            if tag_name == "ins":
                out.append(tok)
        else:
            buf.append(tok)
    flush()
    return "".join(out)


def build_diff_html(prev_html: str, curr_html: str) -> tuple[str, str]:
    m_prev = re.search(r"(<main[^>]*>)(.*?)(</main>)", prev_html, re.S | re.I)
    m_curr = re.search(r"(<main[^>]*>)(.*?)(</main>)", curr_html, re.S | re.I)
    if not m_prev or not m_curr:
        return curr_html, "Updated"

    old_toks = tokenize_html(m_prev.group(2))
    new_toks = tokenize_html(m_curr.group(2))
    sm = difflib.SequenceMatcher(None, old_toks, new_toks, autojunk=False)
    pieces: list[str] = []
    preview_words: list[str] = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            pieces.append("".join(new_toks[j1:j2]))
        elif op == "insert":
            chunk = new_toks[j1:j2]
            pieces.append(wrap_contiguous(chunk, "ins", "__diff_add"))
            if len(preview_words) < 6:
                preview_words.extend(t for t in chunk if not is_html_tag_token(t) and t.strip())
        elif op == "delete":
            chunk = old_toks[i1:i2]
            pieces.append(wrap_contiguous(chunk, "del", "__diff_del"))
            if len(preview_words) < 6:
                preview_words.extend(t for t in chunk if not is_html_tag_token(t) and t.strip())
        elif op == "replace":
            pieces.append(wrap_contiguous(old_toks[i1:i2], "del", "__diff_del"))
            chunk = new_toks[j1:j2]
            pieces.append(wrap_contiguous(chunk, "ins", "__diff_add"))
            if len(preview_words) < 6:
                preview_words.extend(t for t in chunk if not is_html_tag_token(t) and t.strip())

    summary = " ".join(preview_words[:6]).strip()
    if len(summary) > 34:
        summary = summary[:31] + "..."
    diff_main = m_curr.group(1) + "".join(pieces) + m_curr.group(3)
    return curr_html[: m_curr.start()] + diff_main + curr_html[m_curr.end() :], (summary or "Style / layout tweak")


class _MarkdownConverter(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.in_pre = False
        self.parts: list[str] = []
        self.link_href: str | None = None

    def handle_starttag(self, tag: str, attrs):
        t = tag.lower()
        attr_map = dict(attrs)
        cls = set((attr_map.get("class") or "").split())
        if self.skip_depth > 0 or t in ("script", "style", "del") or "callout" in cls:
            if t not in ("br", "hr", "img", "meta", "link"):
                self.skip_depth += 1
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.parts.append(f"\n\n{'#' * int(t[1])} ")
        elif t == "p":
            self.parts.append("\n\n")
        elif t == "br":
            self.parts.append("\n")
        elif t == "hr":
            self.parts.append("\n\n---\n\n")
        elif t in ("strong", "b"):
            self.parts.append("**")
        elif t in ("em", "i"):
            self.parts.append("*")
        elif t == "code" and not self.in_pre:
            self.parts.append("`")
        elif t == "pre":
            self.in_pre = True
            self.parts.append("\n\n```\n")
        elif t == "blockquote":
            self.parts.append("\n\n> ")
        elif t == "li":
            self.parts.append("\n- ")
        elif t == "a":
            self.link_href = attr_map.get("href") or ""
            self.parts.append("[")

    def handle_endtag(self, tag: str):
        t = tag.lower()
        if self.skip_depth > 0:
            if t not in ("br", "hr", "img", "meta", "link"):
                self.skip_depth -= 1
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "blockquote"):
            self.parts.append("\n\n")
        elif t in ("strong", "b"):
            self.parts.append("**")
        elif t in ("em", "i"):
            self.parts.append("*")
        elif t == "code" and not self.in_pre:
            self.parts.append("`")
        elif t == "pre":
            self.in_pre = False
            self.parts.append("\n```\n\n")
        elif t in ("ul", "ol"):
            self.parts.append("\n\n")
        elif t == "a":
            href = self.link_href or ""
            self.link_href = None
            self.parts.append(f"]({href})")

    def handle_data(self, data: str):
        if self.skip_depth > 0:
            return
        if self.in_pre:
            self.parts.append(data)
        else:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_markdown(raw_html: str) -> str:
    m = re.search(r"<main[^>]*>(.*?)</main>", raw_html, re.S | re.I)
    if not m:
        m = re.search(r"<body[^>]*>(.*?)</body>", raw_html, re.S | re.I)
    body = m.group(1) if m else raw_html
    conv = _MarkdownConverter()
    conv.feed(body)
    text = "".join(conv.parts)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def format_commit_time(unix_ts: int) -> str:
    dt = datetime.fromtimestamp(unix_ts)
    t_str = dt.strftime("%I:%M %p").lstrip("0")
    if dt.date() == datetime.now().date():
        return t_str
    return f"{dt.strftime('%b %d')}, {t_str}"


def resolve_target(project_arg: str) -> tuple[Path, Path]:
    p = Path(project_arg).expanduser().resolve()
    if p.is_file():
        return p.parent, p
    idx = p / "index.html"
    if idx.exists():
        return p, idx
    htmls = sorted(p.glob("*.html"))
    if htmls:
        return p, htmls[0]
    return p, idx


def find_chrome() -> str | None:
    for candidate in ("chromium", "chromium-browser", "google-chrome"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _inject_theme_attr(raw_html: str, theme: str) -> str:
    t = "dark" if theme == "dark" else "light"
    m = re.search(r"<html\b([^>]*)>", raw_html, re.I)
    if not m:
        return f'<!DOCTYPE html><html lang="en" class="ld-preview" data-theme="{t}"><head></head><body>{raw_html}</body></html>'
    attrs = m.group(1)
    if re.search(r'\bdata-theme\s*=', attrs, re.I):
        new_attrs = re.sub(r'\bdata-theme\s*=\s*(?:"[^"]*"|\'[^\']*\'|\S+)', f'data-theme="{t}"', attrs, count=1, flags=re.I)
    else:
        new_attrs = attrs + f' data-theme="{t}"'
    m_cls = re.search(r'\bclass\s*=\s*("([^"]*)"|\'([^\']*)\')', new_attrs, re.I)
    if m_cls:
        existing = m_cls.group(2) if m_cls.group(2) is not None else m_cls.group(3)
        parts = existing.split()
        if "ld-preview" not in parts:
            parts.append("ld-preview")
        new_attrs = new_attrs[: m_cls.start()] + f'class="{" ".join(parts)}"' + new_attrs[m_cls.end() :]
    else:
        new_attrs = new_attrs + ' class="ld-preview"'
    return raw_html[: m.start()] + f"<html{new_attrs}>" + raw_html[m.end() :]


def _inject_into_head(raw_html: str, snippet: str) -> str:
    m_end = re.search(r"</head>", raw_html, re.I)
    if m_end:
        return raw_html[: m_end.start()] + snippet + "\n" + raw_html[m_end.start() :]
    m_html = re.search(r"<html\b[^>]*>", raw_html, re.I)
    if m_html:
        return raw_html[: m_html.end()] + f"\n<head>{snippet}</head>\n" + raw_html[m_html.end() :]
    return f"<head>{snippet}</head>\n" + raw_html


def _render_text_material_html(title: str, raw_text: str) -> str:
    escaped = html.escape(raw_text)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title>"
        "<style>"
        "body{margin:24px auto;max-width:860px;padding:0 20px;background:#ffffff;color:#172027;"
        'font-family:"IBM Plex Sans",-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;'
        "font-size:15px;line-height:1.6;}"
        "pre{white-space:pre-wrap;word-break:break-word;font:inherit;margin:0;}"
        "</style></head><body>"
        f"<pre>{escaped}</pre></body></html>"
    )


class ProjectContext:
    def __init__(self, pid: str, title: str, target_dir: Path, target_file: Path, icon: str | None = None):
        self.pid = pid
        self.title = title
        self.target_dir = target_dir
        self.target_file = target_file
        self.comments_file = target_dir / "comments.json"
        self.icon = pick_tab_icon(title, pid, target_file.name, explicit_icon=icon, default_icon="folder")
        self.git_enabled = False
        self.removed = False
        self.versions = {"doc": 1, "comments": 1, "materials": 1}
        self.state = {
            "html_mtime": None,
            "html_sha": None,
            "comments_sha": None,
            "comments_corrupt": False,
            "materials_sig": None,
            "git_head": None,
            "history": [],
            "commit_cache": {},
            "comments": [],
        }

    @property
    def api_base(self) -> str:
        return f"/p/{urllib.parse.quote(self.pid)}" if MULTI_PROJECT_MODE else ""

    @property
    def page_url(self) -> str:
        return f"{self.api_base}/" if MULTI_PROJECT_MODE else "/"

    def version_snapshot_locked(self) -> dict:
        return {
            "boot": BOOT_ID,
            "shell": SHELL_HASH,
            "projects": PROJECTS_HASH,
            "doc": self.versions["doc"],
            "comments": self.versions["comments"],
            "materials": self.versions["materials"],
        }

    def materials_signature(self) -> str:
        mat_dir = self.target_dir / "materials"
        if not mat_dir.is_dir():
            return ""
        parts = []
        for p in sorted(mat_dir.iterdir()):
            if p.is_file():
                try:
                    st = p.stat()
                    parts.append(f"{p.name}:{st.st_mtime_ns}:{st.st_size}")
                except OSError:
                    pass
        return "|".join(parts)

    def run_git(self, *git_args, check: bool = False):
        return subprocess.run(
            ["git", "-C", str(self.target_dir), *git_args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=check,
        )

    def ensure_git_repo(self):
        if not shutil.which("git"):
            self.git_enabled = False
            return
        resolved = self.target_dir.resolve()
        # Never auto-commit inside live-doc-server itself
        try:
            if resolved.is_relative_to(BASE_DIR.resolve()):
                self.git_enabled = False
                return
        except Exception:
            pass
        # Isolated project repo directly in target_dir
        if (resolved / ".git").exists():
            self.git_enabled = True
            return
        # Multi-file repository safety guard: if nested inside an existing parent Git repo, disable auto-commit
        for parent in resolved.parents:
            if (parent / ".git").exists():
                self.git_enabled = False
                return
        self.target_dir.mkdir(parents=True, exist_ok=True)
        res = self.run_git("init")
        self.git_enabled = res.returncode == 0

    def git_head_hash(self) -> str:
        if not self.git_enabled:
            return ""
        res = self.run_git("rev-parse", "HEAD")
        return res.stdout.strip() if res.returncode == 0 else ""

    def commit_target_locked(self, summary: str) -> bool:
        if not self.git_enabled or not self.target_file.exists():
            return False
        fname = self.target_file.name
        self.run_git("add", "--", fname)
        st = self.run_git("status", "--porcelain", "--", fname)
        if not st.stdout.strip():
            return False
        cfg_args = []
        if self.run_git("config", "user.name").returncode != 0:
            cfg_args.extend(["-c", f"user.name={DEFAULT_AUTHOR}"])
        if self.run_git("config", "user.email").returncode != 0:
            cfg_args.extend(["-c", "user.email=live-doc-server@localhost"])
        msg = (summary or "Updated").replace("\n", " ").strip()
        res = self.run_git(*cfg_args, "commit", "-m", msg, "--", fname)
        return res.returncode == 0

    def load_git_history_locked(self):
        if not self.git_enabled:
            return
        fname = self.target_file.name
        res = self.run_git("log", "--reverse", "--format=%H%x1f%h%x1f%at%x1f%s", "--", fname)
        if res.returncode != 0:
            self.state["history"] = []
            self.state["git_head"] = ""
            return
        cache = self.state["commit_cache"]
        loaded = []
        for idx, line in enumerate(res.stdout.splitlines()):
            if not line.strip():
                continue
            parts = line.split("\x1f", 3)
            if len(parts) != 4:
                continue
            full_hash, short_hash, ts_str, subject = parts
            prev_hash = loaded[-1]["hash"] if loaded else ""
            cache_key = f"{full_hash}:{prev_hash}"
            if cache_key in cache:
                entry = cache[cache_key]
            else:
                show = self.run_git("show", f"{full_hash}:{fname}")
                if show.returncode != 0:
                    continue
                doc_html = show.stdout
                if idx == 0:
                    diff_html = doc_html
                else:
                    diff_html, _ = build_diff_html(loaded[-1]["html"], doc_html)
                try:
                    time_label = format_commit_time(int(ts_str))
                except ValueError:
                    time_label = ""
                entry = {
                    "id": short_hash,
                    "snapshotId": full_hash,
                    "hash": full_hash,
                    "short": short_hash,
                    "is_root": idx == 0,
                    "time": time_label,
                    "html": doc_html,
                    "diff_html": diff_html,
                    "summary": subject or ("Initial snapshot" if idx == 0 else "Updated"),
                }
                cache[cache_key] = entry
            loaded.append(entry)
        self.state["history"] = loaded
        self.state["git_head"] = loaded[-1]["hash"] if loaded else ""

    def _read_comments_disk_locked(self, strict_conflict: bool = False) -> bool:
        """Reload comments.json if its SHA-256 changed on disk. Returns True if changed."""
        if not self.comments_file.exists():
            new_sha = "MISSING"
            self.state["comments_corrupt"] = False
            if self.state["comments_sha"] != new_sha:
                was_init = self.state["comments_sha"] is not None
                self.state["comments"] = []
                self.state["comments_sha"] = new_sha
                return was_init
            return False

        raw_bytes = self.comments_file.read_bytes()
        new_sha = hashlib.sha256(raw_bytes).hexdigest()
        if self.state["comments_sha"] == new_sha:
            if strict_conflict and self.state.get("comments_corrupt"):
                raise CommentConflictError("comments.json on disk is malformed")
            return False
        was_init = self.state["comments_sha"] is not None
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
            if not isinstance(parsed, list):
                raise ValueError("comments.json must contain a JSON list")
        except Exception as exc:
            self.state["comments_corrupt"] = True
            self.state["comments_sha"] = new_sha
            if strict_conflict:
                raise CommentConflictError(f"comments.json on disk is malformed: {exc}") from exc
            # Keep last-known-good in memory
            return False
        self.state["comments_corrupt"] = False
        self.state["comments"] = parsed
        self.state["comments_sha"] = new_sha
        return was_init

    def mutate_comments(self, mutator) -> tuple[list, int]:
        """Atomically refresh, mutate, fsync+replace comments.json, and bump version."""
        with LOCK:
            self._read_comments_disk_locked(strict_conflict=True)
            working = json.loads(json.dumps(self.state["comments"]))
            result = mutator(working)
            if result is None:
                return None, self.versions["comments"]
            payload = (json.dumps(working, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            tmp_path = None
            try:
                self.comments_file.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=str(self.comments_file.parent),
                    prefix=".comments.",
                    suffix=".tmp",
                    delete=False,
                ) as tf:
                    tf.write(payload)
                    tf.flush()
                    os.fsync(tf.fileno())
                    tmp_path = Path(tf.name)
                os.replace(tmp_path, self.comments_file)
                tmp_path = None
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
            self.state["comments"] = working
            self.state["comments_sha"] = hashlib.sha256(payload).hexdigest()
            self.versions["comments"] += 1
            snapshot = json.loads(json.dumps(working))
            ver = self.versions["comments"]
            COND.notify_all()
            return snapshot, ver

    def refresh_state(self) -> bool:
        html_exists = self.target_file.exists()
        html_mtime = self.target_file.stat().st_mtime_ns if html_exists else 0
        mat_sig = self.materials_signature()
        cur_head = self.git_head_hash() if self.git_enabled else ""

        with LOCK:
            st = self.state
            any_changed = False
            doc_changed = False

            if self.git_enabled and cur_head != (st["git_head"] or ""):
                was_init = st["git_head"] is not None
                self.load_git_history_locked()
                if was_init:
                    doc_changed = True

            if html_exists and st["html_mtime"] != html_mtime:
                try:
                    raw_bytes = self.target_file.read_bytes()
                    new_sha = hashlib.sha256(raw_bytes).hexdigest()
                    new_html = raw_bytes.decode("utf-8", errors="replace")
                except OSError:
                    new_sha = st["html_sha"]
                    new_html = None
                if new_html is not None and new_sha != st["html_sha"]:
                    hist = st["history"]
                    was_init = st["html_sha"] is not None
                    if self.git_enabled:
                        if not hist:
                            if self.commit_target_locked("Initial snapshot"):
                                self.load_git_history_locked()
                                if was_init:
                                    doc_changed = True
                        elif new_html != hist[-1]["html"]:
                            _, summary = build_diff_html(hist[-1]["html"], new_html)
                            if self.commit_target_locked(summary):
                                self.load_git_history_locked()
                                doc_changed = True
                    else:
                        if not hist:
                            hist.append(
                                {
                                    "id": "snap-0",
                                    "snapshotId": f"snap-0-{new_sha[:8]}",
                                    "hash": f"snap-0-{new_sha[:8]}",
                                    "short": "Baseline",
                                    "is_root": True,
                                    "time": datetime.now().strftime("%I:%M %p").lstrip("0"),
                                    "html": new_html,
                                    "diff_html": new_html,
                                    "summary": "Initial snapshot",
                                }
                            )
                            if was_init:
                                doc_changed = True
                        elif new_html != hist[-1]["html"]:
                            diff_html, summary = build_diff_html(hist[-1]["html"], new_html)
                            idx = len(hist)
                            sid = f"snap-{idx}-{new_sha[:8]}"
                            hist.append(
                                {
                                    "id": f"snap-{idx}",
                                    "snapshotId": sid,
                                    "hash": sid,
                                    "short": f"Edit #{idx}",
                                    "is_root": False,
                                    "time": datetime.now().strftime("%I:%M %p").lstrip("0"),
                                    "html": new_html,
                                    "diff_html": diff_html,
                                    "summary": summary,
                                }
                            )
                            doc_changed = True
                    st["html_sha"] = new_sha
                st["html_mtime"] = html_mtime

            if doc_changed:
                self.versions["doc"] += 1
                any_changed = True

            if self._read_comments_disk_locked(strict_conflict=False):
                self.versions["comments"] += 1
                any_changed = True

            if st["materials_sig"] != mat_sig:
                if st["materials_sig"] is not None:
                    self.versions["materials"] += 1
                    any_changed = True
                st["materials_sig"] = mat_sig

            if any_changed:
                COND.notify_all()
            return any_changed

    def load_materials(self) -> list[dict]:
        mat_dir = self.target_dir / "materials"
        if not mat_dir.is_dir():
            return []
        mat_resolved = mat_dir.resolve()
        allowed = {".pdf", ".html", ".htm", ".md", ".txt"}
        tabs_file = mat_dir / "tabs.json"
        entries: list[dict] = []
        prefix = self.api_base
        if tabs_file.is_file():
            try:
                raw_tabs = json.loads(tabs_file.read_text(encoding="utf-8"))
                if isinstance(raw_tabs, list):
                    for item in raw_tabs:
                        if not isinstance(item, dict):
                            continue
                        fname = str(item.get("file") or "").strip()
                        if not fname:
                            continue
                        cand = (mat_resolved / fname).resolve()
                        if cand.is_relative_to(mat_resolved) and cand.is_file() and cand.suffix.lower() in allowed:
                            tid = str(item.get("id") or re.sub(r"[^a-z0-9]+", "-", cand.stem.lower()).strip("-"))
                            title = str(item.get("title") or cand.stem).strip()
                            icon = pick_tab_icon(title, tid, fname, explicit_icon=item.get("icon"))
                            entries.append(
                                {
                                    "id": tid,
                                    "title": title,
                                    "file": fname,
                                    "icon": icon,
                                    "url": f"{prefix}/materials/{urllib.parse.quote(fname)}",
                                    "kind": "pdf" if cand.suffix.lower() == ".pdf" else "html",
                                }
                            )
            except Exception:
                entries = []
        if not entries:
            for cand in sorted(mat_dir.iterdir()):
                if cand.is_file() and cand.suffix.lower() in allowed:
                    stem = re.sub(r"^\d+[-_ ]*", "", cand.stem)
                    title = stem.replace("-", " ").replace("_", " ").strip().title() or cand.name
                    tid = re.sub(r"[^a-z0-9]+", "-", cand.stem.lower()).strip("-") or cand.name
                    icon = pick_tab_icon(title, tid, cand.name)
                    entries.append(
                        {
                            "id": tid,
                            "title": title,
                            "file": cand.name,
                            "icon": icon,
                            "url": f"{prefix}/materials/{urllib.parse.quote(cand.name)}",
                            "kind": "pdf" if cand.suffix.lower() == ".pdf" else "html",
                        }
                    )
        return entries

    def resolve_snapshot(self, rev_param: str, view_param: str) -> tuple[dict | None, str]:
        with LOCK:
            hist = list(self.state["history"])
        if not hist:
            return None, "clean"
        rv = (rev_param or "").strip()
        vw = (view_param or "").strip().lower()
        if rv == "clean":
            return hist[-1], "clean"
        if not rv or rv == "latest":
            entry = hist[-1]
            mode = "clean" if vw == "clean" else ("clean" if entry.get("is_root") else "diff")
            return entry, mode
        rv_low = rv.lower()
        entry = next(
            (
                h
                for h in hist
                if h["id"].lower() == rv_low
                or h["snapshotId"].lower() == rv_low
                or h["hash"].lower().startswith(rv_low)
            ),
            hist[-1],
        )
        mode = "clean" if vw == "clean" else ("clean" if entry.get("is_root") else "diff")
        return entry, mode

    def prepare_doc_html(
        self,
        rev_param: str,
        view_param: str,
        theme_param: str,
        prefs: dict,
        export_mode: bool = False,
    ) -> tuple[str, str]:
        entry, mode = self.resolve_snapshot(rev_param, view_param)
        if entry is None:
            return (
                '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"></head>'
                "<body><main class=\"document\"><p>Target HTML file not found.</p></main></body></html>",
                "empty",
            )
        raw_html = entry["html"] if mode == "clean" else entry["diff_html"]
        snap_id = entry["snapshotId"]
        if export_mode:
            css = build_print_css(prefs, include_overrides=True)
            injected = f'\n<style id="__ld_page_rule">\n{css}\n</style>'
            return _inject_into_head(raw_html, injected), snap_id

        doc_html = _inject_theme_attr(raw_html, theme_param)
        css = build_print_css(prefs, include_overrides=False)
        dark_first_paint = (
            '\nhtml[data-theme="dark"], html[data-theme="dark"] > body { color-scheme: dark; background: transparent; color: #dbe3e6; }'
            if theme_param == "dark"
            else ""
        )
        injected = (
            f'\n<meta name="ld-snapshot-id" content="{html.escape(snap_id, quote=True)}">'
            '\n<link rel="stylesheet" href="/__ui/document.css">'
            f'\n<style id="__ld_page_rule">\n{css}{dark_first_paint}\n</style>'
        )
        return _inject_into_head(doc_html, injected), snap_id

    def api_state_payload(self) -> dict:
        with LOCK:
            hist_meta = [
                {
                    "id": h["id"],
                    "snapshotId": h["snapshotId"],
                    "short": h["short"],
                    "isRoot": bool(h.get("is_root")),
                    "time": h["time"],
                    "summary": h["summary"],
                }
                for h in self.state["history"]
            ]
            comments = json.loads(json.dumps(self.state["comments"]))
            versions = self.version_snapshot_locked()
            projects_snapshot = list(PROJECTS)
        materials = self.load_materials()
        projects_list = []
        if MULTI_PROJECT_MODE:
            for p in projects_snapshot:
                p_mats = [{"id": m["id"], "title": m["title"], "url": m["url"]} for m in p.load_materials()]
                projects_list.append(
                    {
                        "id": p.pid,
                        "title": p.title,
                        "icon": p.icon,
                        "url": p.page_url,
                        "materials": p_mats,
                    }
                )
        return {
            "project": {
                "id": self.pid if MULTI_PROJECT_MODE else "",
                "title": self.title,
                "apiBase": self.api_base,
                "pageUrl": self.page_url,
                "targetFile": self.target_file.name,
            },
            "projects": projects_list,
            "multiProject": MULTI_PROJECT_MODE,
            "gitEnabled": self.git_enabled,
            "author": DEFAULT_AUTHOR,
            "printConfig": PRINT_CONFIG,
            "versions": versions,
            "history": hist_meta,
            "comments": comments,
            "materials": materials,
        }


def load_projects_config(config_path: Path, initial: bool = False) -> bool:
    global PROJECTS_CONFIG_MTIME, PROJECTS_HASH, PROJECTS, PROJECTS_BY_ID
    try:
        mtime = config_path.stat().st_mtime_ns
    except OSError:
        return False
    if not initial and mtime == PROJECTS_CONFIG_MTIME:
        return False
    try:
        raw_text = config_path.read_text(encoding="utf-8")
        raw = json.loads(raw_text)
    except Exception as exc:
        if initial:
            raise RuntimeError(f"Failed to read projects config {config_path}: {exc}") from exc
        return False
    items = raw.get("projects") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        if initial:
            raise RuntimeError(f"Invalid projects config {config_path}: expected a JSON list")
        return False

    base_dir = config_path.parent.resolve()
    existing_by_key = {(p.pid, p.target_file.resolve()): p for p in PROJECTS}
    new_list: list[ProjectContext] = []
    new_by_id: dict[str, ProjectContext] = {}
    seen_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_path = str(item.get("path") or item.get("dir") or item.get("target") or "").strip()
        if not raw_path:
            continue
        p_path = Path(raw_path).expanduser()
        p_path = (base_dir / p_path).resolve() if not p_path.is_absolute() else p_path.resolve()
        t_dir, t_file = resolve_target(str(p_path))
        title = str(item.get("title") or t_dir.name).strip() or t_dir.name
        raw_id = str(item.get("id") or re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or t_dir.name.lower())
        pid = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw_id).strip("-") or "project"
        base_pid = pid
        suffix = 2
        while pid in seen_ids:
            pid = f"{base_pid}-{suffix}"
            suffix += 1
        seen_ids.add(pid)
        icon = item.get("icon")
        key = (pid, t_file.resolve())
        ctx = existing_by_key.get(key)
        if ctx is not None:
            ctx.title = title
            ctx.icon = pick_tab_icon(title, pid, t_file.name, explicit_icon=icon, default_icon="folder")
        else:
            ctx = ProjectContext(pid, title, t_dir, t_file, icon=icon)
            ctx.ensure_git_repo()
            with LOCK:
                ctx.load_git_history_locked()
            ctx.refresh_state()
        new_list.append(ctx)
        new_by_id[pid] = ctx

    if not new_list:
        if initial:
            raise RuntimeError(f"Projects config {config_path} has no valid project entries")
        return False

    new_hash = hashlib.sha256(
        json.dumps([(p.pid, p.title, str(p.target_file)) for p in new_list]).encode("utf-8")
    ).hexdigest()[:16]

    with LOCK:
        old_projects = list(PROJECTS)
        new_set = set(new_list)
        for old_p in old_projects:
            if old_p not in new_set:
                old_p.removed = True
        PROJECTS_CONFIG_MTIME = mtime
        PROJECTS_HASH = new_hash
        PROJECTS = new_list
        PROJECTS_BY_ID = new_by_id
        COND.notify_all()
    return True


def get_default_project() -> ProjectContext:
    with LOCK:
        return PROJECTS[0]


def resolve_request_project(path: str) -> tuple[ProjectContext | None, str]:
    if MULTI_PROJECT_MODE:
        m = re.match(r"^/p/([^/]+)(/.*)?$", path)
        if m:
            pid = urllib.parse.unquote(m.group(1))
            sub = m.group(2) if m.group(2) is not None else ""
            with LOCK:
                proj = PROJECTS_BY_ID.get(pid)
            return proj, sub
    return get_default_project(), path


def refresh_all_projects():
    if PROJECTS_CONFIG_FILE is not None:
        load_projects_config(PROJECTS_CONFIG_FILE, initial=False)
    with LOCK:
        projs = list(PROJECTS)
    for p in projs:
        p.refresh_state()


def watcher():
    global SHELL_HASH
    warned_mtime = None
    pending_ui_hash = None
    pending_ui_ts = 0.0
    while not RESTART_EVENT.is_set():
        try:
            refresh_all_projects()
            cur_ui_hash = compute_ui_hash()
            if cur_ui_hash != SHELL_HASH:
                now = time.monotonic()
                if pending_ui_hash != cur_ui_hash:
                    pending_ui_hash = cur_ui_hash
                    pending_ui_ts = now
                elif now - pending_ui_ts >= 0.15:
                    with LOCK:
                        SHELL_HASH = cur_ui_hash
                        COND.notify_all()
                    pending_ui_hash = None
            else:
                pending_ui_hash = None

            if SCRIPT_PATH.exists():
                cur_mtime = SCRIPT_PATH.stat().st_mtime_ns
                if cur_mtime != SCRIPT_MTIME:
                    try:
                        compile(SCRIPT_PATH.read_text(encoding="utf-8"), str(SCRIPT_PATH), "exec")
                    except SyntaxError as exc:
                        if warned_mtime != cur_mtime:
                            print(f"SyntaxError in {SCRIPT_PATH.name} ({exc}); waiting to restart...", flush=True)
                            warned_mtime = cur_mtime
                    else:
                        print(f"Code change detected in {SCRIPT_PATH.name}, restarting...", flush=True)
                        RESTART_EVENT.set()
                        with LOCK:
                            COND.notify_all()
                        if HTTPD is not None:
                            HTTPD.shutdown()
                        return
        except Exception:
            pass
        time.sleep(0.15)


ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}


def is_allowed_host(host_header: str | None) -> bool:
    if not host_header:
        return True
    raw = host_header.strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        hostname = raw[: end + 1] if end != -1 else raw
    else:
        hostname = raw.split(":", 1)[0]
    return hostname in ALLOWED_HOSTS


def is_same_origin(origin_header: str | None, expected_port: int) -> bool:
    if not origin_header:
        return True
    parsed = urllib.parse.urlparse(origin_header.strip())
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return port == expected_port


class LiveHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _check_host(self) -> bool:
        if not is_allowed_host(self.headers.get("Host")):
            self.send_json({"error": "forbidden host"}, status=403)
            return False
        return True

    def _check_mutation_security(self, require_json: bool = False) -> bool:
        if not self._check_host():
            return False
        if not is_same_origin(self.headers.get("Origin"), PORT):
            self.send_json({"error": "cross-origin request blocked"}, status=403)
            return False
        if require_json:
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self.send_json({"error": "application/json content-type required"}, status=415)
                return False
        return True

    def send_bytes(self, data: bytes, content_type: str, status: int = 200, extra_headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, status: int = 200, extra_headers: dict | None = None):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_bytes(data, "application/json; charset=utf-8", status=status, extra_headers=extra_headers)

    def read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid json") from exc
        if not isinstance(data, dict):
            raise ValueError("json object required")
        return data

    def _serve_ui_asset(self, asset_name: str):
        if asset_name not in UI_ALLOWLIST or "/" in asset_name or "\\" in asset_name:
            self.send_error(404)
            return
        ui_resolved = UI_DIR.resolve()
        cand = (ui_resolved / asset_name).resolve()
        if not cand.is_relative_to(ui_resolved) or not cand.is_file():
            self.send_error(404)
            return
        self.send_bytes(cand.read_bytes(), UI_ALLOWLIST[asset_name])

    def _serve_pdf_viewer(self, proj: ProjectContext, qs: dict):
        raw_src = (qs.get("src") or [""])[0].strip()
        expected_prefix = f"{proj.api_base}/materials/" if proj.api_base else "/materials/"
        if raw_src.startswith(expected_prefix):
            mat_sub = raw_src[len(proj.api_base) :] if proj.api_base else raw_src
        elif raw_src.startswith("/materials/"):
            mat_sub = raw_src
            if proj.api_base:
                raw_src = f"{proj.api_base}{raw_src}"
        else:
            self.send_bytes(b"Invalid PDF path", "text/plain; charset=utf-8", status=400)
            return
        if not mat_sub.startswith("/materials/") or "\\" in raw_src:
            self.send_bytes(b"Invalid PDF path", "text/plain; charset=utf-8", status=400)
            return
        rel = urllib.parse.unquote(mat_sub[len("/materials/") :])
        mat_root = (proj.target_dir / "materials").resolve()
        candidate = (mat_root / rel).resolve()
        if not candidate.is_relative_to(mat_root) or not candidate.is_file() or candidate.suffix.lower() != ".pdf":
            self.send_bytes(b"PDF not found", "text/plain; charset=utf-8", status=404)
            return
        viewer_path = (UI_DIR / "pdf-viewer.html").resolve()
        if not viewer_path.is_file():
            self.send_error(500)
            return
        viewer_html = (
            viewer_path.read_text(encoding="utf-8")
            .replace("__PDF_TITLE__", html.escape(candidate.stem))
            .replace("__PDF_SRC__", html.escape(raw_src, quote=True))
            .replace("__PDF_SRC_JSON__", json.dumps(raw_src, ensure_ascii=False))
        )
        self.send_bytes(viewer_html.encode("utf-8"), "text/html; charset=utf-8")

    def _serve_export_pdf(self, proj: ProjectContext, qs: dict):
        chrome_bin = find_chrome()
        if not chrome_bin or not proj.target_file.is_file():
            self.send_json({"error": "Headless Chromium not found"}, status=501)
            return
        raw_prefs = {
            "paper": (qs.get("paper") or [""])[0],
            "font": (qs.get("font") or [""])[0],
            "size": (qs.get("size") or [""])[0],
            "line": (qs.get("line") or [""])[0],
            "margin": (qs.get("margin") or [""])[0],
        }
        prefs = normalize_print_prefs(raw_prefs, mode="api")
        rev_param = (qs.get("rev") or ["clean"])[0]
        entry, _ = proj.resolve_snapshot(rev_param, "clean")
        snap_id = entry["snapshotId"] if entry else "clean"

        doc_qs = urllib.parse.urlencode(
            {
                "rev": snap_id,
                "view": "clean",
                "export": "1",
                "paper": prefs["paper"],
                "font": prefs["font"],
                "margin": f"{prefs['margin']:.2f}",
                **({"size": f"{prefs['size']:.2f}"} if prefs["size"] is not None else {}),
                **({"line": f"{prefs['line']:.2f}"} if prefs["line"] is not None else {}),
            }
        )
        render_url = f"http://127.0.0.1:{PORT}{proj.api_base}/__doc?{doc_qs}"
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", proj.target_dir.name or "document").strip("-") or "document"
        tmp_pdf = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as fp:
                tmp_pdf = Path(fp.name)
            proc = subprocess.run(
                [
                    chrome_bin,
                    "--headless=new",
                    "--no-sandbox",
                    "--disable-gpu",
                    "--no-pdf-header-footer",
                    f"--print-to-pdf={tmp_pdf}",
                    render_url,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
            )
            if proc.returncode != 0 or not tmp_pdf.exists() or tmp_pdf.stat().st_size == 0:
                self.send_json({"error": "PDF export failed"}, status=500)
                return
            pdf_bytes = tmp_pdf.read_bytes()
            self.send_bytes(
                pdf_bytes,
                "application/pdf",
                status=200,
                extra_headers={"Content-Disposition": f'attachment; filename="{slug}.pdf"'},
            )
        except Exception as exc:
            self.send_json({"error": str(exc)}, status=500)
        finally:
            if tmp_pdf is not None:
                try:
                    tmp_pdf.unlink(missing_ok=True)
                except OSError:
                    pass

    def _serve_export_git_zip(self, proj: ProjectContext):
        git_dir = proj.target_dir / ".git"
        if not proj.git_enabled or not git_dir.is_dir():
            self.send_json({"error": "No Git repository for this project"}, status=404)
            return
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", proj.target_dir.name or "document").strip("-") or "document"
        tmp_zip = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
                tmp_zip = Path(tf.name)
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                if proj.target_file.is_file():
                    zf.write(proj.target_file, f"{slug}/{proj.target_file.name}")
                for root, _dirs, files in os.walk(git_dir):
                    for fn in files:
                        fp = Path(root) / fn
                        rel_git = fp.relative_to(proj.target_dir).as_posix()
                        zf.write(fp, f"{slug}/{rel_git}")
            data = tmp_zip.read_bytes()
            self.send_bytes(
                data,
                "application/zip",
                status=200,
                extra_headers={"Content-Disposition": f'attachment; filename="{slug}-git.zip"'},
            )
        except Exception as exc:
            self.send_json({"error": str(exc)}, status=500)
        finally:
            if tmp_zip is not None:
                try:
                    tmp_zip.unlink(missing_ok=True)
                except OSError:
                    pass

    def _serve_events(self, proj: ProjectContext):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            self.wfile.write(b"retry: 400\n\n")
            with LOCK:
                snap = proj.version_snapshot_locked()
            seen = json.dumps(snap, sort_keys=True)
            self.wfile.write(f"data: {seen}\n\n".encode("utf-8"))
            self.wfile.flush()
            while not RESTART_EVENT.is_set():
                removed = False
                replacement_url = "/"
                with LOCK:
                    COND.wait(timeout=15.0)
                    if RESTART_EVENT.is_set():
                        return
                    if proj.removed:
                        removed = True
                        replacement_url = PROJECTS[0].page_url if PROJECTS else "/"
                    else:
                        snap = proj.version_snapshot_locked()
                        cur = json.dumps(snap, sort_keys=True)
                if removed:
                    payload = json.dumps({"url": replacement_url})
                    self.wfile.write(f"event: project-removed\ndata: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    return
                if cur != seen:
                    seen = cur
                    self.wfile.write(f"data: {seen}\n\n".encode("utf-8"))
                    self.wfile.flush()
                else:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_GET(self):
        if not self._check_host():
            return
        parsed = urllib.parse.urlparse(self.path)
        raw_path = parsed.path

        # Global routes (independent of project)
        if raw_path in ("/favicon.svg", "/favicon.ico"):
            self.send_bytes(SITE_FAVICON_SVG.encode("utf-8"), "image/svg+xml; charset=utf-8")
            return
        if raw_path.startswith("/__ui/"):
            asset_name = urllib.parse.unquote(raw_path[len("/__ui/") :])
            self._serve_ui_asset(asset_name)
            return

        if PROJECTS_CONFIG_FILE is not None:
            load_projects_config(PROJECTS_CONFIG_FILE, initial=False)
        proj, path = resolve_request_project(raw_path)
        if proj is None:
            self.send_error(404)
            return

        if MULTI_PROJECT_MODE and raw_path == "/":
            loc = proj.page_url + (f"?{parsed.query}" if parsed.query else "")
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if MULTI_PROJECT_MODE and path == "":
            loc = proj.page_url + (f"?{parsed.query}" if parsed.query else "")
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        proj.refresh_state()
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/__events":
            self._serve_events(proj)
            return

        if path == "/__api/state":
            self.send_json(proj.api_state_payload())
            return

        if path == "/__doc":
            rev_param = (qs.get("rev") or [""])[0]
            view_param = (qs.get("view") or [""])[0]
            theme_param = (qs.get("theme") or ["light"])[0]
            export_mode = (qs.get("export") or [""])[0] == "1"
            raw_prefs = {
                "paper": (qs.get("paper") or [""])[0],
                "font": (qs.get("font") or [""])[0],
                "size": (qs.get("size") or [""])[0],
                "line": (qs.get("line") or [""])[0],
                "margin": (qs.get("margin") or [""])[0],
            }
            prefs = normalize_print_prefs(raw_prefs, mode="api")
            doc_html, snap_id = proj.prepare_doc_html(rev_param, view_param, theme_param, prefs, export_mode=export_mode)
            self.send_bytes(
                doc_html.encode("utf-8"),
                "text/html; charset=utf-8",
                extra_headers={"X-Doc-Snapshot-Id": snap_id},
            )
            return

        if path == "/__comments":
            with LOCK:
                comments = json.loads(json.dumps(proj.state["comments"]))
                ver = proj.versions["comments"]
            self.send_json(comments, extra_headers={"X-Comments-Version": str(ver)})
            return

        if path == "/__pdf_viewer":
            self._serve_pdf_viewer(proj, qs)
            return

        if path == "/__export.pdf":
            self._serve_export_pdf(proj, qs)
            return

        if path == "/__export.git.zip":
            self._serve_export_git_zip(proj)
            return

        if path == "/__export.md":
            rev_param = (qs.get("rev") or ["clean"])[0]
            entry, _ = proj.resolve_snapshot(rev_param, "clean")
            if entry is None:
                self.send_error(404)
                return
            md_text = html_to_markdown(entry["html"])
            slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", proj.target_dir.name or "document").strip("-") or "document"
            self.send_bytes(
                md_text.encode("utf-8"),
                "text/markdown; charset=utf-8",
                extra_headers={"Content-Disposition": f'attachment; filename="{slug}.md"'},
            )
            return

        if path in ("/", "/index.html", f"/{proj.target_file.name}"):
            shell_path = (UI_DIR / "shell.html").resolve()
            if not shell_path.is_file():
                self.send_error(500)
                return
            self.send_bytes(shell_path.read_bytes(), "text/html; charset=utf-8")
            return

        # Path-contained material or project static assets
        rel = urllib.parse.unquote(path.lstrip("/"))
        if not rel or "\\" in rel:
            self.send_error(404)
            return
        if rel.startswith("materials/"):
            mat_root = (proj.target_dir / "materials").resolve()
            sub = rel[len("materials/") :]
            cand = (mat_root / sub).resolve()
            if not cand.is_relative_to(mat_root) or not cand.is_file():
                self.send_error(404)
                return
            suf = cand.suffix.lower()
            if suf in (".md", ".txt"):
                rendered = _render_text_material_html(cand.stem, cand.read_text(encoding="utf-8", errors="replace"))
                self.send_bytes(rendered.encode("utf-8"), "text/html; charset=utf-8")
                return
            ctype, _ = mimetypes.guess_type(str(cand))
            if suf in (".html", ".htm"):
                ctype = "text/html; charset=utf-8"
            elif suf == ".pdf":
                ctype = "application/pdf"
            self.send_bytes(cand.read_bytes(), ctype or "application/octet-stream")
            return

        proj_root = proj.target_dir.resolve()
        cand = (proj_root / rel).resolve()
        if not cand.is_relative_to(proj_root) or not cand.is_file():
            self.send_error(404)
            return
        # Never expose .git or dotfiles via static route
        if any(part.startswith(".") for part in cand.relative_to(proj_root).parts):
            self.send_error(404)
            return
        ctype, _ = mimetypes.guess_type(str(cand))
        self.send_bytes(cand.read_bytes(), ctype or "application/octet-stream")

    def do_POST(self):
        if not self._check_mutation_security(require_json=True):
            return
        parsed = urllib.parse.urlparse(self.path)
        proj, path = resolve_request_project(parsed.path)
        if proj is None:
            self.send_error(404)
            return
        proj.refresh_state()

        if path == "/__comments":
            try:
                body = self.read_json_body()
            except ValueError as exc:
                self.send_json({"error": str(exc)}, status=400)
                return
            content = str(body.get("content") or "").strip()
            if not content:
                self.send_json({"error": "content required"}, status=400)
                return
            quote = str(body.get("quote") or "").strip()
            anchor = str(body.get("anchor") if body.get("anchor") is not None else quote).strip()
            author = str(body.get("author") or DEFAULT_AUTHOR).strip() or DEFAULT_AUTHOR
            role = str(body.get("role") or ("user" if author.lower() == DEFAULT_AUTHOR.lower() else "reviewer")).strip()
            note = str(body.get("note") or "").strip()
            occ = body.get("occurrence")
            comment = {
                "id": f"c-{uuid.uuid4().hex[:8]}",
                "author": author,
                "role": role,
                "createdTime": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "quote": quote,
                "anchor": anchor,
                "note": note,
                "content": content,
                "resolved": False,
                "replies": [],
            }
            if isinstance(occ, int) and not isinstance(occ, bool) and occ >= 0:
                comment["occurrence"] = occ
            try:
                comments, ver = proj.mutate_comments(lambda lst: lst.append(comment) or True)
            except CommentConflictError as exc:
                self.send_json({"error": str(exc)}, status=409)
                return
            self.send_json(comments, status=201, extra_headers={"X-Comments-Version": str(ver)})
            return

        m_reply = re.match(r"^/__comments/([^/]+)/reply$", path)
        if m_reply:
            cid = urllib.parse.unquote(m_reply.group(1))
            try:
                body = self.read_json_body()
            except ValueError as exc:
                self.send_json({"error": str(exc)}, status=400)
                return
            content = str(body.get("content") or "").strip()
            if not content:
                self.send_json({"error": "content required"}, status=400)
                return
            author = str(body.get("author") or DEFAULT_AUTHOR).strip() or DEFAULT_AUTHOR

            def add_reply(lst):
                target = next((c for c in lst if c.get("id") == cid), None)
                if target is None:
                    return None
                target.setdefault("replies", []).append(
                    {
                        "id": f"r-{uuid.uuid4().hex[:8]}",
                        "author": author,
                        "createdTime": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "content": content,
                    }
                )
                return True

            try:
                comments, ver = proj.mutate_comments(add_reply)
            except CommentConflictError as exc:
                self.send_json({"error": str(exc)}, status=409)
                return
            if comments is None:
                self.send_json({"error": "not found"}, status=404)
                return
            self.send_json(comments, status=200, extra_headers={"X-Comments-Version": str(ver)})
            return

        m_res = re.match(r"^/__comments/([^/]+)/resolve$", path)
        if m_res:
            cid = urllib.parse.unquote(m_res.group(1))
            try:
                self.read_json_body()
            except ValueError as exc:
                self.send_json({"error": str(exc)}, status=400)
                return

            def toggle_resolve(lst):
                target = next((c for c in lst if c.get("id") == cid), None)
                if target is None:
                    return None
                target["resolved"] = not bool(target.get("resolved"))
                return True

            try:
                comments, ver = proj.mutate_comments(toggle_resolve)
            except CommentConflictError as exc:
                self.send_json({"error": str(exc)}, status=409)
                return
            if comments is None:
                self.send_json({"error": "not found"}, status=404)
                return
            self.send_json(comments, status=200, extra_headers={"X-Comments-Version": str(ver)})
            return

        self.send_error(404)

    def do_DELETE(self):
        if not self._check_mutation_security(require_json=False):
            return
        parsed = urllib.parse.urlparse(self.path)
        proj, path = resolve_request_project(parsed.path)
        if proj is None:
            self.send_error(404)
            return
        proj.refresh_state()

        m_del = re.match(r"^/__comments/([^/]+)$", path)
        if m_del:
            cid = urllib.parse.unquote(m_del.group(1))

            def remove_one(lst):
                before = len(lst)
                lst[:] = [c for c in lst if c.get("id") != cid]
                return True if len(lst) != before else None

            try:
                comments, ver = proj.mutate_comments(remove_one)
            except CommentConflictError as exc:
                self.send_json({"error": str(exc)}, status=409)
                return
            if comments is None:
                self.send_json({"error": "not found"}, status=404)
                return
            self.send_json(comments, status=200, extra_headers={"X-Comments-Version": str(ver)})
            return

        self.send_error(404)

    def log_message(self, format, *args):
        pass


class ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    global PORT, DEFAULT_AUTHOR, MULTI_PROJECT_MODE, PROJECTS_CONFIG_FILE, PROJECTS, PROJECTS_BY_ID, HTTPD, SHELL_HASH
    parser = argparse.ArgumentParser(description="Live-reload HTML editor preview with diff history and comments.")
    parser.add_argument(
        "target",
        nargs="?",
        default=str(BASE_DIR / "example"),
        help="Directory containing index.html, path to an HTML file, or path to a projects.json manifest.",
    )
    parser.add_argument(
        "--projects",
        default=None,
        help="Path to a projects.json manifest listing projects to expose in the top project bar.",
    )
    parser.add_argument("--port", type=int, default=PORT, help="Port to bind (default: 8765 or $PORT).")
    parser.add_argument("--author", default=DEFAULT_AUTHOR, help="Default author name for new comments/replies.")
    args = parser.parse_args()

    PORT = args.port
    DEFAULT_AUTHOR = args.author
    SHELL_HASH = compute_ui_hash()

    config_candidate: Path | None = None
    if args.projects:
        config_candidate = Path(args.projects).expanduser().resolve()
    else:
        tp = Path(args.target).expanduser().resolve()
        if tp.is_file() and tp.suffix.lower() == ".json":
            config_candidate = tp
        elif tp.is_dir() and (tp / "projects.json").is_file() and not (tp / "index.html").is_file():
            config_candidate = (tp / "projects.json").resolve()

    if config_candidate is not None:
        MULTI_PROJECT_MODE = True
        PROJECTS_CONFIG_FILE = config_candidate
        load_projects_config(config_candidate, initial=True)
    else:
        MULTI_PROJECT_MODE = False
        target_dir, target_file = resolve_target(args.target)
        single_ctx = ProjectContext(
            pid="default",
            title=target_dir.name or "Project",
            target_dir=target_dir,
            target_file=target_file,
        )
        single_ctx.ensure_git_repo()
        with LOCK:
            single_ctx.load_git_history_locked()
            PROJECTS = [single_ctx]
            PROJECTS_BY_ID = {single_ctx.pid: single_ctx}
        single_ctx.refresh_state()

    threading.Thread(target=watcher, daemon=True).start()
    with ReusableTCPServer(("127.0.0.1", PORT), LiveHandler) as httpd:
        HTTPD = httpd
        if MULTI_PROJECT_MODE:
            names = ", ".join(p.title for p in PROJECTS)
            print(
                f"Serving {len(PROJECTS)} projects ({names}) from {PROJECTS_CONFIG_FILE} at http://127.0.0.1:{PORT}/",
                flush=True,
            )
        else:
            p0 = PROJECTS[0]
            print(
                f"Serving {p0.target_file} (+ {p0.comments_file.name}) with SSE + history + comments at http://127.0.0.1:{PORT}/",
                flush=True,
            )
        httpd.serve_forever()
    if RESTART_EVENT.is_set():
        os.execv(sys.executable, [sys.executable, *sys.argv])


if __name__ == "__main__":
    main()
