# Live Doc Server Architecture

This document specifies the target greenfield architecture for `live-doc-server`. It describes only the end-state design, not migration steps.

## 1. Purpose, Scope, and Core Philosophy

`live-doc-server` is a local, zero-dependency HTML document previewer and review workbench built on Python 3 stdlib and vanilla browser APIs. It serves live-reloading drafts, Git Edit History diffs, inline text-anchored comments, print-like Pages mode, zoom, light/dark/device themes, section word-count brackets, HTML/PDF material tabs with double-column spread view, and headless Chromium PDF export.

Design principles:

- **Zero dependencies, zero build step.** Python 3 stdlib only. No pip packages, npm, bundler, TypeScript, or frontend framework.
- **Single-command launch, symlink-safe.** `python3 live_server.py [target] [--projects ...] [--port ...] [--author ...]` works identically when invoked directly or through a symlink. All bundled UI assets resolve via `BASE_DIR = Path(__file__).resolve().parent` and `UI_DIR = BASE_DIR / "ui"`.
- **Trusted local content boundary & localhost security.** Bind strictly to `127.0.0.1`. Validate `Host` is `localhost` or `127.0.0.1` (blocking DNS rebinding), and require `Content-Type: application/json` plus same-origin `Origin` (when present) on mutating `POST`/`DELETE` routes (blocking CSRF). Same-origin iframes establish CSS and layout isolation for trusted local documents; HTML materials (less trusted than the user's own draft) run with `sandbox="allow-same-origin"` (no scripts) unless explicitly trusted. The PDF viewer stays separately trusted. Draft frames run unsandboxed for native printing and script compatibility (with a single clear policy rather than optional modes).
- **Structural bug prevention.** Eliminate whole classes of bugs (CSS cascade collisions, measured-vs-displayed width mismatches, zoom fighting `!important`, TDZ initialization errors, SSE reloads racing toasts, comment highlights altering line wraps, lost external edits) through clear ownership rules instead of ad-hoc patches.
- **Keep it small and boring.** Prefer explicit data flow, pure functions, and native browser primitives over frameworks or clever abstractions.

## 2. The Seven Architectural Rules

1. **Cascade isolation.** The shell and user document live in separate DOM trees. The shell owns the top-level document; the draft lives in a same-origin `<iframe id="__draft_frame">`. Shell CSS never touches user markup, and user CSS never touches shell controls. Zero `!important` warfare.
2. **Single geometry owner.** Only `document.js` changes draft layout, typography, and pagination. Only `zoom.js` scales presentation surfaces (draft workspace and HTML material frames). No other module reads or writes scale transforms, paper sizes, or sheet heights.
3. **Unscaled measurement parity.** Pagination always measures unscaled CSS pixels inside `#__draft_frame` using a source container whose box model and inner content width match the rendered sheet inner width bit-for-bit. Sheet edges use `box-shadow` (zero CSS `border`).
4. **Geometry-neutral annotations.** Comment highlights add zero padding, margin, or border. Creating, editing, resolving, or deleting a comment never alters text wrapping and never triggers pagination.
5. **Single canonical text identity.** Every draft revision has one immutable logical text stream (`TextIndex`) with reversible offset mapping, excluding diff deletions and UI overlays. Comments, word counts, section brackets, selection HUD, and jump navigation all share this identity.
6. **Surgical SSE updates.** Typed resource snapshots (`boot`, `shell`, `doc`, `comments`, `materials`, `projects`) keep the shell alive across content and comment updates. A comment write never reloads the application and never races with toast display.
7. **Deterministic init before first render.** Boot completes in strict order: load constants, fetch `/__api/state`, validate preferences, construct `state`, bind listeners and `ResizeObserver`, open SSE, then trigger the first coalesced `rAF` render. No empty `catch` blocks around ordinary initialization logic.

## 3. Directory and Module Layout

```text
live-doc-server/
├── live_server.py              # CLI, watcher, HTTP/SSE server, Git history, token diff,
│                               # atomic comments, PRINT_CONFIG, PDF/git/markdown export
├── ui/                         # Served from /__ui/<asset> (strict allowlist, no traversal)
│   ├── shell.html              # Static top-level app shell markup
│   ├── shell.css               # Shell-only layout, tokens, themes, responsive drawers (zero !important)
│   ├── document.css            # Minimal stylesheet injected into draft iframe (sheets, highlights, diffs, themes, print)
│   ├── pdf-viewer.html         # Standalone PDF.js viewer page
│   ├── app.js                  # Boot sequence, /__api/state hydration, SSE dispatch, shortcuts, spotlight, notifications
│   ├── store.js                # Single state object, coalesced rAF scheduler, docLoadId, prefs persistence, window.__ld
│   ├── zoom.js                 # Sole zoom owner: ResizeObserver on #__doc_scroll, clipped #__zoom_box, transform:scale surface
│   ├── document.js             # Draft iframe lifecycle, intrinsic auto-height, atom measurement, sheet rendering, brackets
│   ├── pagination.js           # Pure computePageSlices() + mapDocYToSheetY() + inverse mapping (zero DOM access)
│   ├── text_index.js           # Immutable logical TextIndex, word counts, section limits, anchor match, highlight projection
│   ├── comments.js             # Comments sidebar, selection popover, Ctrl+Enter submit, delete dialog, version guard, toasts
│   ├── history.js              # Edit History sidebar, revision switching, diff hunk prev/next navigation
│   └── materials.js            # Material tabs, HTML/PDF viewer, independent material zoom, spread mode + scroll sync
├── example/                    # Sample HTML document for standalone launch
├── scripts/
│   └── run_mutation_check.py   # Baseline-first mutation harness (copies live_server.py + ui/)
└── tests/
    ├── run_tests.py            # Test runner with browser/count enforcement
    ├── support/                # cdp.py, firefox.py, server.py, doc.py, pagination.py, pdf.py, visual.py, generators.py
    └── test_*.py               # API, security, pagination, UI, workflows, export, visual, Firefox BiDi suites
```

All browser JS uses native ES modules loaded via `<script type="module" src="/__ui/app.js">` with module-relative imports (`./store.js`, etc.). No bundler, no transpiler, no generated single-file artifact.

## 4. Server Architecture, CLI, and HTTP/SSE Contract (`live_server.py`)

### 4.1 CLI and Path Resolution

```text
python3 live_server.py [target] [--projects manifest.json] [--port 8765] [--author Name]
```

- `BASE_DIR = Path(__file__).resolve().parent` (follows symlinks cleanly).
- `UI_DIR = BASE_DIR / "ui"`.
- Target modes:
  - Single directory containing `index.html`, or a direct `.html` file path.
  - Multi-project manifest via `--projects`, a `.json` positional arg, or a directory containing `projects.json` without `index.html`.
- Multi-project mode prefixes all project routes with `/p/<pid>`; single-project mode serves directly at `/`.
- Bare `/` in multi-project mode responds `302` to the default project URL (preserving query parameters such as `?tab=...` and `?rev=...`).

### 4.2 Single Source of Truth for Print Settings

`live_server.py` defines one `PRINT_CONFIG` dictionary and sends it in `/__api/state`:

```python
PRINT_CONFIG = {
    "papers": {
        "letter": {"label": "US Letter (8.5 x 11 in)", "css": "letter", "w": 816, "h": 1056},
        "a4":     {"label": "A4 (210 x 297 mm)",       "css": "a4",     "w": 794, "h": 1123},
    },
    "fonts": {
        "default":   {"label": "Document default",       "stack": None},
        "times":     {"label": "Times New Roman",        "stack": '"Times New Roman", Times, serif'},
        "georgia":   {"label": "Georgia",                "stack": 'Georgia, "Times New Roman", serif'},
        "garamond":  {"label": "EB Garamond / Garamond", "stack": '"EB Garamond", Garamond, Georgia, serif'},
        "arial":     {"label": "Arial",                  "stack": 'Arial, Helvetica, sans-serif'},
        "helvetica": {"label": "Helvetica",              "stack": '"Helvetica Neue", Helvetica, Arial, sans-serif'},
        "system":    {"label": "System Sans (IBM Plex Sans)", "stack": '"IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif'},
    },
    "uiLimits": {
        "size":   {"min": 8.5, "max": 15.0, "step": 0.5},
        "line":   {"min": 1.0, "max": 2.2,  "step": 0.05},
        "margin": {"min": 0.4, "max": 1.5,  "step": 0.05},
    },
    "apiLimits": {
        "size":   {"min": 6.0, "max": 24.0},
        "line":   {"min": 0.8, "max": 3.0},
        "margin": {"min": 0.2, "max": 2.5},
    },
    "defaults": {"paper": "letter", "font": "default", "size": None, "line": None, "margin": 1.0},
}
```

- **Two explicit ranges, one table.** `uiLimits` constrains interactive combobox controls; `apiLimits` preserves full backward compatibility for direct `GET /__export.pdf` requests.
- **Null defaults preserved.** `font: "default"`, `size: null`, and `line: null` emit no override rule so the document's own typography applies until explicitly overridden. Non-finite values (`NaN`, `Infinity`, non-numeric strings) fall back to defaults.
- **Single print CSS generator (Python).** `build_print_css(prefs)` in `live_server.py` is the **sole** generator of `@page { size: ...; margin: ...; }`, print resets (`body { margin: 0; box-sizing: border-box; }`), and optional typography overrides (`font-family`, `font-size`, `line-height` when non-null). It is injected into `/__doc`, transient print frames, and `/__export.pdf`. Interactively changing `printPrefs` updates validated CSS custom properties inside `#__draft_frame` for instant screen reflow (`document.css` uses `html.ld-pages > body` to neutralize author body-box margins/padding/max-width without `!important`), while `/__doc` and `/__export.pdf` remain authoritative for `@page` print output (note: `body >` author selectors are documented as unsupported inside preview wrapper).

### 4.3 HTTP Routes

`GET /__ui/<asset>` and `GET /favicon.ico` are global across projects. All other routes accept optional `/p/<pid>` prefix in multi-project mode.

| Method & Path | Response | Notes |
|---|---|---|
| `GET /__ui/<asset>` | Static file (`Cache-Control: no-store`) | Exact allowlist of files directly inside `UI_DIR`; proper MIME types (`.js` as `text/javascript; charset=utf-8`); rejects traversal, symlinks outside `UI_DIR`, and unknown names with `404` (never falls through to project assets). |
| `GET /favicon.ico` (or `/__favicon.svg`) | Global SVG/ICO (`200`) | Preserved across single- and multi-project modes. |
| `GET /` (or `/p/<pid>/`) | `ui/shell.html` (`200`) | Pure static HTML shell with zero template string replacement. Client derives `apiBase` from `location.pathname` and hydrates from `/__api/state`. |
| `GET /__api/state` | JSON object (`200`) | `{ project, projects, multiProject, gitEnabled, author, printConfig, versions, history, comments, materials }`. |
| `GET /__doc?rev=<rev>&view=<clean\|diff>&theme=<light\|dark>&paper=...&font=...&size=...&line=...&margin=...` | Prepared HTML (`200`) | Serves an exact immutable revision snapshot (both Git commits and in-memory Git-disabled snapshots receive stable immutable IDs; `rev=latest` resolves server-side to the current snapshot ID and returns it in `X-Doc-Snapshot-Id` so printing/exporting never switches mid-edit; `latest` diff compares `HEAD` vs `HEAD~1` after auto-commit, or clean if only 1 commit exists; `rev=clean` serves clean target without diff markup). Server stamps `data-theme="<light\|dark>"` directly onto `<html>` on the first byte so dark mode never flashes white on reload. Uses project-relative URL `/__doc` (or `/p/<pid>/__doc`) so relative asset URLs resolve naturally **without** injecting `<base>` (preserving `#fragment` links!). If the author file itself has a `<base>`, leave it untouched. Injects only `<link rel="stylesheet" href="/__ui/document.css">` and `<style id="__ld_page_rule">` (never shell HTML or shell JS). |
| `GET /__events` | `text/event-stream` (`200`) | Sends `retry: 400\n\n`, emits typed snapshot `{ boot, shell, doc, comments, materials, projects }` on connect and whenever a version changes. Socket writes happen strictly outside `LOCK`. Before closing a stream whose project was removed or remapped in `projects.json`, emit a final `event: project-removed` payload pointing at the replacement default URL (so clients redirect cleanly instead of hitting permanent `404` on `EventSource` reconnect); close cleanly on `RESTART_EVENT`. |
| `GET /__comments` | JSON array (`200`) + `X-Comments-Version` | Authoritative comment list and its monotonic integer version. |
| `POST /__comments` | JSON array (`201`) + `X-Comments-Version` | Validates UTF-8 JSON dict (`400` bad JSON/non-dict/blank `content`), refreshes disk state under `LOCK` first, persists atomically (`os.replace`), supports `quote`, `anchor`, `note`, `occurrence`, `author`. |
| `POST /__comments/<id>/reply` | JSON array (`200`) + `X-Comments-Version` | `400` invalid JSON/blank content, `404` unknown id. |
| `POST /__comments/<id>/resolve` | JSON array (`200`) + `X-Comments-Version` | Toggles `resolved`; `404` unknown id. |
| `DELETE /__comments/<id>` | JSON array (`200`) + `X-Comments-Version` | Removes comment; `404` unknown id. |
| `GET /__pdf_viewer?src=...` | `ui/pdf-viewer.html` (`200`) | Validates `src` stays strictly under project `materials/` (`400` bad path/backslash, `404` missing or symlink escape). |
| `GET /__export.pdf?...` | `application/pdf` (`200`) | Exports exact requested immutable revision snapshot (`rev` / `snapshotId`, defaulting to clean latest) using headless Chromium against the clean HTML with `build_print_css(normalize_print_prefs(qs, mode="api"))`, explicit print margin/reset rules, preserved relative asset resolution (served over the local HTTP server or with preserved project-URL resolution so relative images/fonts always load!), and `--no-pdf-header-footer`. Returns `501` if Chromium unavailable. |
| `GET /__export.git.zip` | `application/zip` (`200`) | Safe snapshot export when Git is enabled (`404` if disabled): packs project target history without leaking unrelated repository files outside the project or credentials. |
| `GET /__export.md` | `text/markdown; charset=utf-8` (`200`) | Clean Markdown export of the target HTML revision (preserving existing export contract). |
| `GET /materials/<path>` | File (`200`) | Path-contained static serving (`.pdf`, `.html`, `.htm`, `.md`, `.txt`, images/assets). Rejects traversal and resolved symlink escapes outside `materials/`. |
| `GET /<relpath>` | File (`200`) | Path-contained project-relative assets (images, fonts, CSS) resolved relative to project root. Rejects traversal and escapes outside project dir. |

### 4.4 Token Diff Correctness

`tokenize_html(fragment)` in `live_server.py` MUST treat HTML entities case-insensitively (`#X` hex, `#` decimal, named), respect quoted `>` inside tags, match Unicode word characters (`[\w'’\-]+` for words like `café`), preserve bare literal `<` and `&` characters (e.g., `2 < 3`, `AT&T`, `A & B`, `&#X41;`), **skip diffing inside `<script>` and `<style>` blocks**, and **never wrap tag tokens in `<ins>` or `<del>`**:

```python
TAG_OR_TOKEN_RE = re.compile(
    r"""<(?:[!/A-Za-z][^>"']*(?:"[^"]*"|'[^']*')*)*>|&(?:#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);|[&<]|[\w'’\-]+|\s+|[^\s\w<&]+"""
)
```

Invariant: stripping `<del class="__diff_del">` elements and unwrapping `<ins class="__diff_ins">` elements from any diff HTML reproduces the exact visible text of the current document (verified directly against `AT&T`, `A & B`, `&#X41;`, `2 < 3`, `café`, `<script>`/`<style>` blocks, and attributes containing `>`).

### 4.5 Persistence, Git Safety, Material Discovery, and Watcher

- **Comment persistence and conflict guard.** Under `LOCK`, before any comment mutation:
  1. Re-read `comments.json` bytes and compare SHA-256 hash against the last read hash (never rely solely on `mtime_ns`/`size`, which miss equal-size same-tick edits). If changed externally, reload and validate JSON first. If external file is malformed JSON, keep last-known-good in memory and return `409` rather than overwriting the user's broken file.
  2. Apply the mutation to a copy, write to a temp file in the same directory, flush + `fsync`, and replace `comments.json` via `os.replace()`.
  3. Only after `os.replace()` succeeds, update `proj.state["comments"]`, update recorded file SHA-256 hash, and increment `proj.versions["comments"]`.
  4. Notify SSE listeners strictly after releasing/capturing the immutable `(comments_snapshot, version)` tuple.
  *(Limitation: uncoordinated external editors writing simultaneously at the OS syscall level cannot be locked out by Python; the pre-mutation SHA-256 check minimizes silent clobbering.)*
- **Git scope and fallback.** Auto-commit stages **only** `proj.target_file` (never arbitrary assets, comments, materials, or unrelated repo files). Multi-file repository safety guard: only initialize/auto-commit when the target directory is its own isolated project repo (or contains a `.git` initialized by `live_server.py`); if nested inside a larger pre-existing multi-file repository, disable auto-commit and fall back cleanly to in-memory snapshot history (`gitEnabled: false` in `/__api/state`). Both Git commits and in-memory snapshots expose immutable snapshot IDs.
- **Material auto-discovery.** If `materials/tabs.json` is valid, load its tab order and metadata. If missing or invalid JSON, auto-discover `.pdf`, `.html`, `.htm`, `.md`, and `.txt` files directly in `materials/` in natural sorted order.
- **Typed version snapshot & restart semantics.**
  - `boot`: fresh `uuid.uuid4().hex` generated once per server startup (never `os.getpid()`, because `os.execv()` preserves PID on Unix!).
  - `shell`: content hash of files in `UI_DIR` (equality check, not monotonic int).
  - `projects`: content hash of normalized project registry (equality check).
  - `doc`, `comments`, `materials`: per-project monotonic integers within `(projectId, boot)`.
- **Client version reconciliation.** Client tracks `seenVersions` and `appliedVersions` separately. On SSE snapshot:
  - `boot` changed or `shell` changed -> full `location.reload()` (wait until debounced `ui/*` writes settle before emitting).
  - `projects` changed -> re-fetch `/__api/state` and update project bar (if current project was removed, redirect to default project).
  - `doc` > `appliedVersions.doc` -> schedule doc refresh (keeping active tab, scroll anchor, open sidebars, and unsent comment drafts intact; honoring explicit historical revisions).
  - `comments` > `appliedVersions.comments` -> fetch `/__comments`; apply response `(data, ver)` **only if** `ver >= appliedVersions.comments` (never rolling state backward if an older POST response arrives after a newer SSE fetch!).
  - `materials` > `appliedVersions.materials` -> re-fetch `/__api/state` materials list and refresh affected material frames.
- **Watcher exclusions & syntax guard.**
  - Target watcher polls `proj.target_file` exclusively for Git commits and `doc` bumps (excluding `comments.json`, `materials/`, temp files, dotfiles, and `.git/`).
  - `ui/*` watcher debounces ~150ms and bumps `versions.shell` (no process restart).
  - `live_server.py` watcher verifies syntax in memory using `compile(src, path, "exec")` (no bytecode writes, no `py_compile` side effects). Only if compilation succeeds does it set `RESTART_EVENT`, stop the HTTP server, and call `os.execv(sys.executable, [sys.executable, *sys.argv])`. (Note: runtime import errors outside syntax checking are logged on restart rather than silently looping.)

## 5. Shell Layout, Iframe Ownership, and Responsive Design

### 5.1 Top-Level Shell DOM (`ui/shell.html`)

```text
<body>
  <div id="__shell_root">
    <header id="__top_bar">
      <button id="__mobile_menu_btn" aria-label="Open menu">...</button>
      <div id="__project_bar" role="tablist">...</div>        <!-- multi-project mode -->
      <div id="__project_preview_bar" hidden>...</div>        <!-- hover preview of sibling project ?tab= deep links -->
      <div id="__resource_tabs" role="tablist">...</div>      <!-- My Work + material tabs -->
      <div id="__top_actions">
        <button id="__spotlight_trigger" aria-label="Search">...</button>
        <button id="__theme_btn" aria-label="Theme">...</button>
      </div>
    </header>
    <div id="__body_row">
      <aside id="__history_sidebar">...</aside>
      <main id="__workspace" tabindex="-1">
        <div id="__doc_toolbar">...</div>                     <!-- zoom, Pages toggle, Page Settings, Export PDF/MD/Git -->
        <div id="__doc_scroll">                               <!-- sole scroll owner (overflow: auto) -->
          <div id="__zoom_box">                               <!-- clipped outer box (overflow: hidden; scaled W x H) -->
            <div id="__zoom_surface">                         <!-- position: absolute; transform: scale(s); origin: 0 0 -->
              <iframe id="__draft_frame" title="Document"></iframe>
            </div>
          </div>
          <div id="__bracket_layer"></div>                    <!-- section word-count brackets in #__doc_scroll coords -->
        </div>
        <div id="__materials_view" hidden>...</div>           <!-- HTML/PDF material viewer + full-width spread view -->
        <div id="__selection_hud" hidden></div>               <!-- live selection word count HUD -->
        <div id="__selection_popover" hidden>...</div>        <!-- floating "Comment" trigger -->
      </main>
      <aside id="__comments_sidebar">...</aside>
    </div>
    <div id="__toast_stack" aria-live="polite"></div>         <!-- toasts open Notification History on click -->
    <dialog id="__settings_popover">...</dialog>
    <dialog id="__confirm_delete_dialog">...</dialog>
    <dialog id="__spotlight_dialog">...</dialog>
    <dialog id="__notifications_dialog">...</dialog>
    <dialog id="__shortcuts_dialog">...</dialog>
  </div>
</body>
```

### 5.2 Layout, Responsive Breakpoint, and Theme Rules

- **Pure CSS layout.** `#__shell_root` is `height: 100dvh; display: flex; flex-direction: column`; `#__body_row` is `flex: 1; min-height: 0; display: flex`. Zero hardcoded sidebar pixel constants in JavaScript.
- **Mobile drawer breakpoint.** `@media (max-width: 900px)` (900px **inclusive**) switches sidebars into slide-over drawers with a scrim backdrop, maintaining zero horizontal overflow down to `320px`.
- **Zero cascade leakage.** `shell.css` contains zero document selectors (`main.document`, `h1`, `p`, etc.) and zero `!important` rules.
- **Theme propagation.** Resolved theme (`light` or `dark`, tracking `prefers-color-scheme` when `themeMode === "device"`) is written to `data-theme` on **both**:
  - shell `document.documentElement`, and
  - every loaded frame's inner `frame.contentDocument.documentElement` (re-applied on every frame `load` event!).
  - Inside `document.css`, `html[data-theme="dark"]` controls canvas, sheet shadow, highlight, diff, and dark fallback tokens (plus gentle color inversion opt-in/fallback for hardcoded light-only docs).
  - PDF viewer (`ui/pdf-viewer.html`) preserves its independent per-PDF theme-flip (invert) button alongside shell theme sync.
- **Navigation & utility features preserved:**
  - Spotlight (`Cmd/Ctrl+K`) searches both content and navigation destinations (tabs, revisions, comments, settings, exports).
  - Keyboard shortcuts dialog (`?` and `Alt+/`).
  - Notification history dialog opened by clicking a toast (or via Spotlight).
  - Project preview bar shows sibling project tabs on hover with direct `?tab=<id>` deep links.
  - Project-scoped persistence for active tab, comment filter, and scroll position.

## 6. State Store and Render Pipeline (`store.js`)

Single plain state object with one coalesced render scheduler and a **separate** `docLoadId` token for async frame loads:

```js
const state = {
  booted: false,
  apiBase: "",
  multiProject: false,
  gitEnabled: true,
  projects: [],
  project: null,
  author: "Author",
  printConfig: null,
  seenVersions: { boot: "", shell: "", doc: 0, comments: 0, materials: 0, projects: "" },
  appliedVersions: { doc: 0, comments: 0, materials: 0 },

  // Navigation & view mode
  activeTab: "work",            // "work" or material tab id
  revision: "latest",           // "latest" | "clean" | git commit hash
  viewMode: "diff",             // "diff" by default at "/"; "clean" when ?rev=clean
  pagesOn: false,
  draftZoom: 100,               // integer percent: 50..200 (independent from materialZoom)
  materialZoom: 100,            // integer percent: 50..200
  themeMode: "device",          // "light" | "dark" | "device"
  resolvedTheme: "light",
  historyOpen: true,
  commentsOpen: true,
  commentFilter: "open",        // "open" | "resolved" | "all"
  activeCommentId: null,
  activeDiffIdx: 0,
  spreadMode: false,            // per-project boolean for HTML material spread (disabled on PDF tabs)

  // Data
  printPrefs: null,
  history: [],
  comments: [],
  materials: [],
  notifications: [],
  diffHunks: [],

  // Derived runtime state (never persisted)
  textIndex: null,
  slices: [],
  sheetTops: [],
  effectiveScale: 1.0,
  unscaledW: 816,
  unscaledH: 1056,
  docLoadId: 0,                 // incremented ONLY when a new /__doc request starts
  renderSeq: 0,                 // incremented on each completed render commit
};
```

- **Default URL semantics.** `/` opens the latest diff (`viewMode: "diff"`, `revision: "latest"` when Git has a previous commit, otherwise clean); `?rev=clean` opens clean view (`viewMode: "clean"`); `?rev=<hash>` opens that revision diff.
- **Single persistence key per scope.**
  - Global UI prefs (`localStorage["live_doc_prefs_v2"]`): `{ draftZoom, materialZoom, pagesOn, themeMode, historyOpen, commentsOpen, printPrefs }`.
  - Project-scoped UI state (`sessionStorage["live_doc_proj_<pid>"]`): `{ activeTab, commentFilter, scrollAnchor, spreadMode }`.
- **Single coalesced `rAF` flush with exact geometry order:**
  1. `THEME` -> update shell + all loaded frame `documentElement.dataset.theme`.
  2. `CHROME` -> top bar, tabs, toolbar, sidebars, history list.
  3. `DOC` (starts load whenever the load key `${state.revision}|${state.viewMode}|${state.seenVersions.doc}` changes, so live edits to `latest`/`clean` always reload!) -> increment `docLoadId`; set module-level `loadingDocId = state.docLoadId`; load `#__draft_frame` with `&theme=${state.resolvedTheme}`. While `loadingDocId !== null`, `LAYOUT` and `ZOOM_ONLY` are strict no-ops (never measuring `about:blank` or the previous document). Force `img.loading = "eager"` on images and await `fonts.ready` + non-failed images with a bounded timeout (e.g., 3s) so readiness never hangs. Check `loadId === state.docLoadId` (never cancelled by unrelated resizes, theme flips, or comment SSE!). Capture `X-Doc-Snapshot-Id` into `state.loadedSnapshotId`, clear `loadingDocId`, rebuild `TextIndex` (also rebuilt whenever media queries or width changes toggle element visibility), bind frame listeners (`selectionchange`, `keydown`, `mouseup`, link interception), and schedule `LAYOUT | COMMENTS`.
  4. `LAYOUT` (always runs **before** final box sizing; skipped when `loadingDocId !== null`):
     - Compute `scale` and logical iframe width `frameW` from `#__doc_scroll.clientWidth` (`zoom.js`).
     - Apply `frameW` to `#__draft_frame` (in Pages: On, `frameW = paper.w + 2 * canvasPad` so sheet `box-shadow` edges are never clipped by the iframe edge, while `#__ld_source` gets `paper.w - 2 * marginPx` per Section 8.1!).
     - If `pagesOn`, run measurement -> `computePageSlices` -> render sheets.
     - Read intrinsic content height from the flow wrapper (explicitly zeroing root/body outer margins and containing child margins with `display: flow-root` so `getBoundingClientRect().height` never clips trailing margins or overflowing descendants!).
     - Apply `#__zoom_box` (`Math.ceil(frameW * scale)` by `Math.ceil(unscaledH * scale)`) and `#__zoom_surface` (`transform: scale(scale)`).
     - Project section word-count brackets into `#__bracket_layer` (inside `#__doc_scroll`, positioned in a dedicated right rail alongside `#__zoom_box`).
  5. `COMMENTS` -> render sidebar cards + geometry-neutral highlights (never triggers `LAYOUT`).
  6. `ZOOM_ONLY` (Pages: On zoom change or sidebar resize; skipped when `loadingDocId !== null`) -> recompute `scale`, update `#__zoom_box` / `#__zoom_surface`, and re-project `#__bracket_layer` without re-measuring or re-slicing.
  7. `MATERIALS` -> toggle `#__materials_view`, load/zoom HTML/PDF material frames, toggle spread layout.
  8. Increment `state.renderSeq`.
- **Minimal read-only test surface (`window.__ld`).** (Where `pendingDirty` and `loadingDocId` are internal module-scoped variables in `store.js`, exposed read-only via getters:)
  ```js
  window.__ld = {
    get ready() { return state.booted && pendingDirty === 0 && loadingDocId === null; },
    get seq() { return state.renderSeq; },
    snapshot: () => structuredClone({ activeTab: state.activeTab, pagesOn: state.pagesOn, draftZoom: state.draftZoom, materialZoom: state.materialZoom, effectiveScale: state.effectiveScale, sliceCount: state.slices.length, renderSeq: state.renderSeq, versions: state.appliedVersions }),
    getDraftDoc: () => draftFrame.contentDocument,
    computePageSlices,
    mapDocYToSheetY,
  };
  ```

## 7. Zoom, Scrolling, and Iframe Interaction (`zoom.js`)

```text
#__doc_scroll   (overflow: auto; scrollbar-gutter: stable; flex: 1; min-width: 0; position: relative)
└── #__zoom_box (position: relative; overflow: hidden; width: ceil(frameW * scale); height: ceil(unscaledH * scale); margin: 0 auto)
    └── #__zoom_surface (position: absolute; top: 0; left: 0; width: frameW; height: unscaledH; transform: scale(scale); transform-origin: top left)
        └── iframe#__draft_frame (width: 100%; height: 100%; border: 0; scrolling="no")
```

- **Preventing scrollbar feedback loops:** `#__doc_scroll` uses `scrollbar-gutter: stable` and `ResizeObserver` reads `clientWidth` (never `scrollWidth`). Appearing/disappearing vertical scrollbars never oscillate width or trigger infinite reflows.
- **Why `overflow: hidden` on `#__zoom_box`:** Per CSS Transforms, `transform: scale(0.5)` leaves the element's layout overflow at its unscaled width/height. Clipping `#__zoom_box` to `Math.ceil(frameW * scale)` by `Math.ceil(unscaledH * scale)` ensures zero phantom scrollbars at 50% zoom, zero 1px fractional clipping, and full horizontal scrolling at 150%+ zoom.
- **Pages: Off mode:**
  - `scale = state.draftZoom / 100`.
  - Logical width = `Math.max(320, Math.min(820, (scrollClientW - 2 * outerGutter) / scale))` (if `320 * scale > scrollClientW`, horizontal scroll activates cleanly inside `#__doc_scroll`).
  - Document horizontal padding is compensated by dividing by actual scale (`calc(var(--ld-flow-pad-x) / var(--ld-scale, 1))`, which equals `pad * (1 / scale)` so multiplying by `scale` yields exact constant `pad` pixels on screen across zoom levels in both Chromium and Firefox).
  - Zoom change schedules `LAYOUT`.
- **Pages: On mode:**
  - `canvasPad = 16` px on each side; `frameW = paper.w + 2 * canvasPad` (ensuring sheet `box-shadow` edges are never clipped by the iframe boundary!).
  - `#__bracket_layer` sits in a fixed-width right rail reserved inside `#__doc_scroll`.
  - `fitScale = Math.min(1, Math.max(0.25, (scrollClientW - 2 * outerGutter - bracketRailW) / frameW))`.
  - `scale = fitScale * (state.draftZoom / 100)`.
  - Zoom change or sidebar resize schedules `ZOOM_ONLY` (zero reflow, zero re-slicing).
- **Intrinsic auto-height (no `vh` ratchet):**
  - Wrap preview content in `display: flow-root` with root/`body` margins zeroed so `wrapper.getBoundingClientRect().height` captures internal margins cleanly (avoiding `documentElement.scrollHeight`'s viewport-height floor). Attach a `ResizeObserver` on `#__ld_source` with a monotonic growth-cap guard to catch late image loads without looping. Viewport-height units (`vh`/`min-height: 100vh`) inside flowing drafts are documented as unsupported for auto-height preview.
- **Frame event bridging:**
  - `selectionchange` does not bubble across iframe boundaries, so `document.js` attaches `selectionchange`, `mouseup`, `keyup`, and `keydown` listeners directly to every newly loaded `draftFrame.contentDocument`. (Native scroll chaining handles mousewheel scrolling automatically from the non-scrollable iframe to `#__doc_scroll` without manual wheel forwarding.)
  - Intercept clicks inside `#__draft_frame`: `a[href^="#"]` navigates via `mapDocYToSheetY()` on `#__doc_scroll`; external `http(s):` links open with `target="_blank" rel="noopener noreferrer"` so the draft frame never navigates away.
  - Keyboard shortcuts (`Ctrl+P`, `Ctrl+K`, `Alt+/`, `?`, `Escape`) captured inside the focused iframe delegate directly to the shell handler.
  - Coordinate conversion helper `rectToWorkspace(frameRectLocal)`:
    1. `iframeVp = draftFrame.getBoundingClientRect()` (already includes parent `transform: scale`).
    2. `vpX = iframeVp.left + frameRectLocal.left * state.effectiveScale`, `vpY = iframeVp.top + frameRectLocal.top * state.effectiveScale`.
    3. Subtract overlay containing block's `getBoundingClientRect()` origin.
  - Capture selection range immediately on `selectionchange`/`mouseup` before focus moves to the shell comment composer. Persist unsent comment/reply textarea drafts in `sessionStorage` so even a `boot`/`shell` reload never discards typing.

## 8. Pagination Pipeline and Pure Slicer (`document.js` + `pagination.js`)

### 8.1 Explicit Four-Box Model (Pages: On)

Every dimension in US Letter + 1in margin (`paper.w = 816`, `paper.h = 1056`, `margin = 96`):

| Element | `box-sizing` | Width | Height | Padding | Border | Notes |
|---|---|---|---|---|---|---|
| `#__ld_source` (measured) | `border-box` | `624px` (`paper.w - 2*margin`) | intrinsic | `0` | `0` | Measured off-screen at `visibility: hidden; position: absolute; top: 0; left: 0; pointer-events: none` (never `display: none`!). |
| `.ld-sheet` (displayed) | `border-box` | `816px` (`paper.w`) | `1056px` (`paper.h`) | `96px` | `0` | Edge drawn via `box-shadow` (0px border!). |
| `.ld-sheet-viewport` | `border-box` | `100%` (`624px`) | `endY - startY` | `0` | `0` | `overflow: hidden`. |
| `.ld-sheet-clone` | `border-box` | `100%` (`624px`) | intrinsic | `0` | `0` | `margin: 0; max-width: none; transform: translateY(-startY);` |

Because `#__ld_source` and `.ld-sheet-clone` share the exact `624px` borderless content width, zero padding, and identical typography CSS, every wrapped line inside every sheet matches its measured Y coordinate bit-for-bit.

*(Scalability note: full-document cloning costs `O(pages * nodes)`. This is fast and simple for typical academic papers, essays, and scripts up to ~40 pages; if 100+ page docs ever become a target, swap only Stage 4's sheet renderer without touching Stages 1 to 3.)*

### 8.2 Atom Collection

Walk `#__ld_source` recursively through structural containers (`<section>`, `<div>`, `<table>`, `<thead>`, `<tbody>`, `<tfoot>`, `<ul>`, `<ol>`, `<dl>`):

- `<hr class="page-break">` -> `{ forcedBreak: true, top, bottom }`.
- CSS Grid / row-flex containers with `height <= cap` -> atomic block (never torn across sheets).
- `break-inside: avoid` containers with `height <= cap` -> atomic block; if `height > cap`, recurse into children so oversized avoid containers never cause arbitrary mid-glyph slicing.
- Flowing text blocks (`<p>`, `<li>`, `<dt>`, `<dd>`, `<blockquote>`, `<pre>`) with multiple lines -> measure **individual text-node range rects + replaced inline elements**, clustering rects into lines by **baseline/vertical midpoint proximity** (tolerating superscripts, inline images, and tight line heights where font-metric boxes slightly overlap!). Headings (`h1`..`h6`) emit atomic `keepWithNext: true` blocks; standalone replaced elements (`<img>`, `<svg>`, `<canvas>`, `<video>`, `plain <hr>`) and any other unrecognized element emit atomic `{ hasContent: true }` blocks.
- Empty layout-only spacers (`hasContent: false`) never force blank pages on their own.

### 8.3 Pure `computePageSlices(atoms, pageContentH, totalContentH)` Spec

Inputs: sorted atoms (relative to `#__ld_source` top), `cap = Math.max(200, paper.h - 2 * marginPx)`, `docH`.

Rules and invariants:

1. **Hard upper bound.** Every slice satisfies `EPS < (endY - startY) <= cap + EPS` (`EPS = 0.5`), except the empty-document case (`docH === 0`, which returns `[]`). When closing a page at `keptLast.bottom`, keep `Math.min(pageTop + cap + EPS, keptLast.bottom)` (and match the test assertion ceiling to `cap + EPS`) so a line accepted at `cap + 0.25px` never loses its bottom quarter pixel.
2. **Discardable inter-atom whitespace.** Whenever an atom does not fit on the current page and `nextAtom.bottom - nextAtom.top <= cap + EPS`, close the current page at `Math.min(pageTop + cap + EPS, keptLast.bottom)` and **start the next page at `Math.max(prevEndY, nextAtom.top)`** (never overlapping the previous slice, never starting inside blank margin gap). This guarantees two consecutive full-height atoms (`[0, 864]` and `[876, 1740]` with `cap = 864`) produce **exactly two pages**, discarding the 12px empty gap cleanly. (Container borders/backgrounds spanning inter-atom gaps stay intact because `.ld-sheet-clone` renders the full container box.)
3. **Forced breaks.** `<hr class="page-break">` closes the current page at `Math.min(pageTop + cap + EPS, keptLast.bottom)` and sets `pageTop = null` so the next content atom begins a fresh page. Leading, consecutive, and trailing forced breaks emit zero blank pages.
4. **Widow/orphan and heading protection.**
   - Mirror Chromium's standard `widows: 2; orphans: 2` rule (avoiding 1 line alone at the bottom or top of a page when the paragraph has `>= 4` lines and moving 1 line keeps the current page non-empty).
   - Pull up to 3 trailing `keepWithNext` atoms (headings / `break-after: avoid`) onto the next page only if the current page retains at least 1 atom and the moved chain plus next atom fit within `cap`.
5. **Oversized atomic fallback.** If a single atom has `height > cap + EPS`, split it into consecutive chunks of `cap`. Drop any trailing remainder `<= EPS` that contains no painted content; keep painted-content remainders strictly `> EPS` so `EPS < h <= cap + EPS` always holds.
6. **Forward progress & coverage.** Every iteration advances `i` or closes a non-empty page (guaranteed termination). Every content atom's full vertical interval is covered by one or more slices (not merely its midpoint).

### 8.4 Coordinate Mapper (`mapDocYToSheetY`)

Use half-open intervals `[startY, endY)` with explicit affinity:

- `affinity = "start"` (element top, jump target): a `docY` exactly equal to `s.endY` maps to the **next** slice's `startY` (so `864` at the boundary of `[0,864]` and `[864,1728]` lands at the top of page 2, not the bottom of page 1).
- `affinity = "end"` (element bottom, bracket end): a `docY` exactly equal to `s.endY` stays on the **current** slice's bottom.
- **Discarded gap policy:** if `docY` falls strictly inside a discarded gap `(s[i].endY, s[i+1].startY)`, `affinity = "start"` snaps to `s[i+1].startY` and `affinity = "end"` snaps to `s[i].endY`.
- **Pages: Off:** identity mapping (`return docY`).
- Also provide `sheetYToDocY(sheetY, slices, sheetTops, padTop)` for scroll-anchor restoration across Pages: Off <-> On toggles.

### 8.5 Cloned Sheet Clipping, Focus, Copy, and ID Policy

When cloning `#__ld_source` into `.ld-sheet-clone`:
- Use `overflow: clip` on `.ld-sheet-viewport` (never `overflow: hidden`, which still allows programmatic focus-induced scrolling!).
- On `copy` events inside `.ld-sheets`, normalize copied text through `selectionToAnchor()` / visible-slice clipping so cross-sheet selections never duplicate hidden cloned content.
- Keep `id` attributes intact inside `.ld-sheet-clone` (preserving author `#id` CSS rules, `label[for]`, `aria-*`, and SVG `url(#...)` references verbatim!). Intercept `a[href^="#"]` clicks inside `#__draft_frame` and scroll via `mapDocYToSheetY()`. Keep `#__ld_source` hidden via `visibility: hidden` (never `display: none`) and `aria-hidden="true"`, marking cloned copies `aria-hidden` except their visible slice when needed for accessibility.
- Use **text-node ordinal** (identical `TreeWalker(SHOW_TEXT)` index in `#__ld_source` and every `.ld-sheet-clone`) as the explicit, zero-DOM-mutation bridge between source offsets and sheet clone ranges.

## 9. Canonical TextIndex and Comments (`text_index.js` + `comments.js`)

### 9.1 Logical `TextIndex`

Built once per loaded draft revision from `#__ld_source`:

- Excludes `display: none`, `<script>`, `<style>`, `hr.page-break`, and deleted diff tokens (`del.__diff_del`).
- Inserts single-space separators across block boundaries, `<br>`, and table cells (`<td>`, `<th>`) so adjacent words never concatenate (e.g., three paragraphs with `<br>` yield exact word counts).
- Normalizes curly/smart quotes (`‘’` -> `'`, `“”` -> `"`) and collapses whitespace runs in `normText`.
- Stores immutable **logical character offsets** (`[start, end)` in `normText`), never long-lived DOM `{node, offset}` pointers that break when `<mark>` wraps or `normalize()` runs.
- Preserves full existing semantics:
  - `wordCount(rootEl, excludeSelector)` supporting `data-word-min`, `data-word-max`, `data-word-limit`, `data-limit-label`, `data-limit-exclude`. Status is strictly `over` when `n > max`, `under` when `n < min`, `ok` otherwise.
  - Live selection word-count HUD (`#__selection_hud`) showing selected words plus contextual section count when inside a limited section.
  - `resolveAnchor(quote, anchor, occurrence)`: prefers explicit `anchor` over `quote` (matching existing API precedence), finds the `occurrence`-th normalized match (falling back to `0` if fewer matches exist).
  - Deletion-only diff hunks (`del.__diff_del`) are tracked in a separate `diffHunks` list so Prev/Next diff navigation works even when a hunk contains zero live text.

### 9.2 Geometry-Neutral Highlights & Overlapping Comments

- Use the [CSS Custom Highlight API](https://developer.mozilla.org/en-US/docs/Web/API/CSS_Custom_Highlight_API) registered on **the iframe's own `draftFrame.contentWindow.CSS.highlights`** using `new draftFrame.contentWindow.Highlight(...)` (zero DOM mutation, zero wrapping shift, works cleanly across overlapping comments and every `.ld-sheet-clone` via text-node ordinals).
- Style strictly in `document.css` with spec-allowed properties only (`background-color`, `color`, `text-decoration`; no `padding`/`margin`/`border`/`box-shadow`):
  ```css
  ::highlight(ld-comment) {
    background-color: var(--ld-mark-bg);
    text-decoration: underline solid var(--ld-mark-line) 1.5px;
  }
  ::highlight(ld-comment-active) {
    background-color: var(--ld-mark-active-bg);
    text-decoration: underline solid var(--ld-mark-active-line) 2px;
  }
  ```
- In Pages: On, selecting text inside a visible `.ld-sheet-clone` clips endpoints to that slice's visible range and maps the selection back to canonical logical offsets on `#__ld_source`, supporting duplicate quotes on later sheets and multi-range selections in Firefox (`selection.rangeCount`).
- **Comment UX preserved:**
  - `Ctrl+Enter` / `Cmd+Enter` submits both new comments and replies.
  - Confirmation `<dialog>` before `DELETE /__comments/<id>`.
  - Filter tabs (`Open`, `Resolved`, `All`), active card/mark sync, jump-to-comment using `mapDocYToSheetY()`.
  - Toasts show strictly after the HTTP request resolves, never pre-stashed before `fetch`. Clicking a toast opens Notification History.

## 10. Printing and `/__export.pdf` Parity

- **Never put user draft HTML inside the top-level shell document.** A top-level print mirror holding arbitrary author markup/styles would destroy cascade isolation.
- **One clean print path (`Ctrl+P` / `Cmd+P` and Print button):**
  - Always print via a transient, **unsandboxed** hidden iframe loaded from `/__doc?rev=<state.loadedSnapshotId>&view=clean&paper=...&font=...&size=...&line=...&margin=...`, using Python's single `build_print_css()` output, and remove the transient frame on `afterprint`. This guarantees identical printing whether the user is viewing a clean doc, a diff, or Pages: On, with zero shell chrome and zero stale revision risk.
  - Keep a minimal `@media print` rule in `shell.css` as a File-menu print fallback that hides sidebars/toolbars.
  - In PDF material tabs, fall back to printing the PDF directly.
- **`GET /__export.pdf`:**
  - Runs headless Chromium against the requested immutable revision's clean HTML served with `build_print_css(normalize_print_prefs(qs, mode="api"))`, explicit print resets (`margin: 0` on `body` when `@page` owns margins, `box-sizing: border-box`, `--no-pdf-header-footer`), and preserved relative asset resolution over localhost.
  - Parity target: under controlled Chromium settings with matching paper/margin/font prefs, Pages: On approximates print pagination while Chromium's native print engine is authoritative for exported PDF page breaks. (Firefox differs on CSS `widows`/`orphans`.)

## 11. Materials Viewer and Double-Column Spread (`materials.js`)

- Material tabs render inside `#__materials_view`, keeping draft view hidden while a material tab is active.
- **Independent state:** `materialZoom` is separate from `draftZoom` (both applied strictly by `zoom.js`); `spreadMode` is available on HTML/MD/TXT materials and disabled on PDF tabs.
- **PDF materials:** served via `/__pdf_viewer?src=...`; shell zoom controls are hidden because PDF.js owns PDF zoom.
- **HTML / MD / TXT materials:** rendered in isolated same-origin iframe(s) (`iframe.ld-mat-frame`) with `sandbox="allow-same-origin"` (no scripts by default), external zoom scaling via `zoom.js`, and `data-theme` sync.
- **Double-column spread view (simple one-way drive):** two full-width half-workspace columns side-by-side (`1fr 1fr`). The left column owns the scrollbar; the right column is `overflow: hidden` and automatically tracks `leftScrollTop + (clientHeight - 24)` (clamped to max scroll), eliminating bidirectional async scroll feedback loops completely.

## 12. Test Suite and Mutation Harness Architecture

- **Browser parity.** Core invariants run in headless Chromium (CDP); key smoke flows run in headless Firefox (WebDriver BiDi).
- **Clear test adapter (`tests/support/doc.py`).** Separate helpers for:
  - Shell queries (`shell_eval`),
  - Draft iframe queries (`doc_eval`),
  - Top-level viewport hit-test coordinates (`rect_to_viewport`),
  - HTTP response assertions (`http_req`),
  - Waiting on `window.__ld.ready` + advancing `window.__ld.seq` (plus material frame load readiness).
- **Core invariants verified:**
  - **Measured-vs-displayed parity:** `#__ld_source` inner content width equals `.ld-sheet` inner content width (`abs(diff) <= 0.5px`).
  - **Pagination:** every sheet has `EPS < vpH <= pageContentH + EPS` (`EPS = 0.5`), zero blank non-content sheets, exact sequential `Page i / N` footers, verified discardable empty gaps between full-height blocks, exact expected widow/orphan/keep-with-next split decisions on targeted fixtures.
  - **True line-level conservation:** every rendered line / canonical text interval appears visibly on exactly one sheet (never silently dropped or duplicated).
  - **Geometry-neutral annotations:** adding/removing/resolving a comment produces zero shift in line-box coordinates.
  - **Zoom invariants:** Pages: On zoom scales `#__zoom_box` monotonically without changing slice boundaries; Pages: Off zoom keeps visual distance from text edge to paper edge constant in both Chromium and Firefox.
  - **Diff fidelity:** `AT&T`, `A & B`, `&#X41;`, `2 < 3`, attributes containing `>`, HTML entities, and deletions round-trip cleanly to the exact current document text.
  - **No-reload comment SSE:** comment CRUD leaves a **client-side page-instance ID** (`window.__ldInstanceId`, generated on boot) and browser navigation count untouched (never rely on server `boot`, which stays unchanged across client reloads!), shows toast once, and never rolls back state under out-of-order SSE/POST arrival.
  - **Self-restart test:** copies both `live_server.py` and `ui/` when verifying syntax-guarded restart.
  - **PDF parity & visual baselines:** `/__export.pdf` checked semantically with `pdftotext`; synthetic PNG baselines checked with cross-distro FreeType tolerance.
- **Baseline-first mutation harness (`scripts/run_mutation_check.py`).** Copies `live_server.py` and `ui/` into each disposable temp directory, **first asserts the unmodified copy passes**, then applies targeted mutants across Python and `ui/*.js`, distinguishing genuine assertion kills from setup/infrastructure failures. Requires 100% kill rate across all non-equivalent mutants (with any equivalent mutant explicitly reviewed in an allowlist).

## 13. Explicit Non-Goals

- No React, Vue, Svelte, Angular, TypeScript, JSX, npm, webpack, Vite, or any build step.
- No Shadow DOM for user documents (does not isolate `html`/`body`, `@page`, or print rules).
- No `postMessage` RPC protocol (same-origin iframes allow direct `contentDocument` access).
- No Paged.js or third-party paged-media polyfill.
- No one-iframe-per-sheet design (breaks selection and multiplies overhead).
- No PDF-only preview replacing live HTML Pages mode (breaks interactive comments, selection, diffs, and dark mode).
- No WebSockets, Redux, event bus, or reactive proxy library.
- No virtual DOM, custom HTML AST, or premature page virtualization.
- No splitting `live_server.py` into a multi-file Python package.
- No generated single-file bundle artifact.
