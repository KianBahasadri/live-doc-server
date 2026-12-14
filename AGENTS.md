# AGENTS.md — `live-doc-server`

> **CRITICAL — PUBLIC REPOSITORY WARNING (NON-NEGOTIABLE)**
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

`live-doc-server` is a zero-dependency, Python 3 standard-library live-reload server for iterating on HTML documents in a browser alongside an AI agent or editor.

### Architecture
- **`live_server.py`** — Single-file stdlib Python server (`http.server`, `socketserver`, `difflib`, `threading`).
  - **SSE instant reload (`/__events`)**: Watches target `index.html`, `comments.json`, and `materials/` for changes and pushes reload signals.
  - **Self-restarting code watcher**: Watches `live_server.py` itself, verifies syntax with `compile()`, shuts down cleanly, and re-execs via `os.execv` so UI/server edits reload live in the browser (`retry: 400`).
  - **Edit History sidebar**: Tracks in-memory snapshots per session with clickable token-level `<ins>` / `<del>` diffs and a `Clean View` (`/?rev=clean`).
  - **Comments sidebar & API (`/__comments`)**: Anchors comments to text selections inside `<main>`, supports replies, resolve/reopen, and delete, persisted to `<target>/comments.json`. Comments are created exclusively via text selection.
  - **Top reference tabs (`<target>/materials/`)**: Auto-discovers `.pdf`, `.html`, `.md`, `.txt` files (or reads optional `materials/tabs.json`) and renders them in full-height tabs without reloading the draft.
  - **Word count HUD & margin brackets**: Bottom-right selection word count HUD, plus per-section `n / x` margin brackets for any element annotated with `data-word-max` / `data-word-limit` (optional `data-word-min`, `data-limit-label`, `data-limit-exclude`). Neutral monochrome unless over limit (red when `n > max`).
  - **Print-ready (`@media print`)**: Strips all server chrome, sidebars, highlights, zoom, and badges so `Ctrl+P → Save as PDF` outputs only the clean document.

### Conventions
- Keep `live_server.py` **zero-dependency** (Python 3 stdlib only, no `pip`, no build step, no `node_modules`).
- Never hardcode personal names, course names, assignment slugs, or private paths into `live_server.py` or `example/`. Use CLI flags (`--port`, `--author`, `<target>`) or environment variables (`PORT`, `LIVE_DOC_AUTHOR`).
- Verify syntax (`python3 -m py_compile live_server.py`) and test against `./example` before committing changes.
