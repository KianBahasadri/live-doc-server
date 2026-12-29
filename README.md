# live-doc-server

A zero-dependency Python 3 stdlib live-reload server with a static native ES-module UI (`ui/`) for iterating on HTML documents in the browser, complete with surgical SSE updates, Git edit history diffs, geometry-neutral text-anchored comments, print-like Pages mode, zoom controls, light/dark/device themes, reference material tabs with double-column spread view, live selection word counts, margin word-limit brackets, and headless Chromium PDF export.

Built for clean `Ctrl+P` printing and `/__export.pdf`: all UI chrome, diffs, highlights, and badges stay completely isolated from the clean document output.

## Features

- **Surgical SSE updates + self-restart:** Watches your target HTML file, `comments.json`, `materials/`, `ui/`, and `live_server.py`, refreshing content or comments in place without reloading the shell.
- **Cascade-isolated preview:** User drafts render inside a same-origin iframe (`iframe#__draft_frame`) so document CSS and shell controls never interfere.
- **Pages mode & Page Layout settings:** Exact four-box print-like pagination with US Letter / A4 presets, font overrides, margins, and zero-border `box-shadow` sheets.
- **Edit History with inline diffs:** Left sidebar tracks Git commits (or safe in-memory snapshots when nested inside a parent repository) with clickable token-level `<ins>` / `<del>` views and a `Clean View` (`/?rev=clean`).
- **Geometry-neutral comments:** Select any text in the document to add a comment, reply, resolve/reopen, or delete. Highlights use the CSS Custom Highlight API with zero wrapping shift, persisted atomically to `<target>/comments.json`.
- **Reference material tabs & double-column spread:** Drop `.pdf`, `.html`, `.md`, or `.txt` files into `<target>/materials/` (optionally ordered via `materials/tabs.json`) to switch between **My Work** and reference tabs, with independent zoom and side-by-side two-column reading on HTML/text tabs.
- **Word count HUD & margin brackets:**
  - Highlight any text to see exact word usage in the bottom-right HUD.
  - Annotate any container with `data-word-max="400"` (plus optional `data-word-min`, `data-limit-label`, and `data-limit-exclude`) to display a margin bracket and `n / x` counter outside the right edge of the page, turning red when over limit.

## Quickstart

Requires only Python 3.10+ (standard library only, no `pip install`, no `npm`).

```bash
# Run the included sample document
python3 live_server.py ./example

# Run against any external document directory (symlink-safe)
python3 live_server.py /path/to/my-draft --port 8765 --author "Your Name"

# Run in multi-project mode with a projects.json manifest
python3 live_server.py --projects /path/to/projects.json --port 8765
```

Open `http://127.0.0.1:8765/` in your browser.

## Target Directory Layout

```text
my-draft/
├── index.html          # Your document (wrap body content in <main class="document">)
├── comments.json       # Auto-created / updated by the Comments API
└── materials/          # Optional reference tabs (.pdf, .html, .md, .txt)
    ├── tabs.json       # Optional custom tab order & titles
    └── 01-guide.html
```

## Word-Limit Annotations

```html
<section
  data-limit-label="Summary"
  data-word-min="50"
  data-word-max="100"
  data-limit-exclude="h2"
>
  <h2>Summary</h2>
  <p>Only non-excluded child elements are counted and bracketed.</p>
</section>
```

## License

MIT
