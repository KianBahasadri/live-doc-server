# live-doc-server

A zero-dependency, single-file Python 3 live-reload server for iterating on HTML documents in the browser—complete with instant SSE refresh, token-level edit history diffs, inline margin comments, reference material tabs, zoom controls, live selection word counts, and margin word-limit brackets.

Built for clean `Ctrl+P → Save as PDF` workflows: all UI chrome, diffs, highlights, and badges automatically disappear when printing.

## Features

- **Instant SSE live-reload + self-restart:** Watches your target HTML file, `comments.json`, `materials/`, and `live_server.py` itself—automatically reloading your browser on edits.
- **Edit History with inline diffs:** Left sidebar records every edit in the session with clickable token-level `<ins>` / `<del>` views and a `Clean View` (`/?rev=clean`).
- **Inline margin comments:** Select any text in the document to add a comment, reply, resolve/reopen, or delete. Persisted in `<target>/comments.json`.
- **Reference material tabs:** Drop `.pdf`, `.html`, `.md`, or `.txt` files into `<target>/materials/` (optionally ordered via `materials/tabs.json`) to switch between **My Work** and reference tabs in the top bar.
- **Word count HUD & margin brackets:**
  - Highlight any text to see exact word usage in the bottom-right HUD.
  - Annotate any container with `data-word-max="400"` (plus optional `data-word-min`, `data-limit-label`, and `data-limit-exclude`) to display a low-contrast margin bracket and `n / x` counter outside the right edge of the page—staying neutral until it goes over the limit (red).
- **Zoom controls:** Compact `− / 100% / +` pill tucked beside the Comments sidebar (automatically resets to `100%` on print).

## Quickstart

Requires only Python 3.9+ (standard library only—no `pip install`).

```bash
# Run the included sample document
python3 live_server.py ./example

# Run against any external document directory
python3 live_server.py /path/to/my-draft --port 8765 --author "Your Name"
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
