# AGENTS.md, `live-doc-server`

> **CRITICAL, PUBLIC REPOSITORY WARNING (NON-NEGOTIABLE)**
>
> **This is a PUBLIC GitHub repository.** It is **incredibly important** that you **NEVER** accidentally commit, stage, copy, paste, or push:
> - University **course materials** (syllabi, assignment prompts, marking rubrics, lecture slides, transcripts, exams, or readings)
> - **Copyrighted material** of any kind (textbooks, articles, case packs, third-party templates, or non-public documents)
> - **Private or personal materials** (personal assignment drafts, peer-review feedback, classmates' or instructors' names, email addresses, grades, cookies, credentials, or local filesystem paths containing private work)
>
> **How real work stays isolated:**
> - All real drafts, `comments.json` files, and `materials/` PDFs MUST live in a completely separate directory **outside** this repository (for example, `~/drafts/<project-slug>/`) and be passed to `live_server.py` as a CLI path argument.
> - Only generic, 100% original placeholder text may ever live inside `example/`.
> - **Before every `git commit` or `git push`**, explicitly audit `git status`, `git diff --cached`, and newly added filenames/contents to guarantee zero course, copyrighted, or private material is staged. If there is any doubt, **stop and do not commit or push**.

---

## Project Overview

`live-doc-server` is a zero-dependency, Python 3 standard-library live-reload server with a static native ES-module UI (`ui/`) for iterating on HTML documents in a browser alongside an AI agent or editor. See `PLAN.md` for the full architectural specification.

### Architecture
- **`live_server.py`**: Stdlib-only Python server (`http.server`, `socketserver`, `difflib`, `threading`), resolving UI assets symlink-safely via `BASE_DIR = Path(__file__).resolve().parent`.
  - **Localhost security**: Binds to `127.0.0.1`, validates `Host` (`403`), enforces same-origin `Origin` (`403`), and requires `Content-Type: application/json` on mutating `POST` routes (`415`).
  - **Surgical SSE (`/__events`)**: Emits typed snapshots (`boot`, `shell`, `projects`, `doc`, `comments`, `materials`) so comment and content updates keep the shell alive without full reloads.
  - **Self-restarting watcher**: Watches `live_server.py` (guarded with in-memory `compile()`), `ui/*` (debounced `shell` hash bump), and each project's target HTML, `comments.json`, and `materials/`.
  - **Edit History & diff engine**: Tracks Git commits (with ancestor-repo safety guard falling back to in-memory snapshots) with token-level `<ins>` / `<del>` diffs and clean exports (`/__export.pdf`, `/__export.md`, `/__export.git.zip`).
  - **Atomic comments API (`/__comments`)**: Conflict-checked SHA-256 reloads, `fsync` + `os.replace` writes, and monotonic `X-Comments-Version` headers.
- **`ui/`**: Zero-build static ES-module shell served from `/__ui/<asset>` (strict allowlist):
  - `shell.html`, `shell.css`, `document.css`, `pdf-viewer.html`
  - `app.js`, `store.js`, `zoom.js`, `document.js`, `pagination.js`, `text_index.js`, `comments.js`, `history.js`, `materials.js`
  - **Cascade isolation**: Shell lives in top-level DOM; drafts render inside same-origin `iframe#__draft_frame`; HTML materials run in `sandbox="allow-same-origin"` frames.
  - **Geometry-neutral annotations**: Comment highlights use the CSS Custom Highlight API inside the draft iframe with zero DOM mutation.
  - **Exact four-box Pages mode**: Pure `computePageSlices()` + `mapDocYToSheetY()` in `pagination.js`, zero-border `box-shadow` sheets, and transient clean print iframes.

### Conventions
- Keep `live_server.py` and `ui/` **zero-dependency** (Python 3 stdlib + native browser ES modules only, no `pip`, no `npm`, no build step).
- Never hardcode personal names, course names, assignment slugs, or private paths into `live_server.py`, `ui/`, `tests/`, or `example/`.
- Verify syntax (`python3 -m py_compile live_server.py`), run `python3 run_tests.py --require-browser --min-tests 55`, and run `python3 scripts/run_mutation_check.py` before committing changes.
