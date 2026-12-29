/**
 * Comments sidebar, geometry-neutral CSS Custom Highlights inside iframe#__draft_frame,
 * selection popover, Ctrl+Enter submission, delete confirmation dialog, and version-guarded CRUD.
 */

import { mapDocYToSheetY } from "./pagination.js";
import { collectTextNodes, logicalRangeToDomRange, resolveAnchor } from "./text_index.js";
import {
  DIRTY,
  saveProjectSession,
  scheduleRender,
  state,
} from "./store.js";
import {
  getDraftDoc,
  getDraftFrame,
  getDraftSource,
  getSelectionSnapshot,
  getSheetClones,
  scrollDocYIntoView,
} from "./document.js";
import { rectToWorkspace } from "./zoom.js";

let pendingDeleteId = null;
let pendingAnchor = null;
let renderedRanges = []; // [{ commentId, range }] for click-on-highlight hit testing
let toastFn = null;

export function registerToastFn(fn) {
  toastFn = fn;
}

function notify(msg, tone = "good") {
  if (toastFn) toastFn(msg, tone);
}

function draftStorageKey() {
  const pid = (state.project && state.project.id) || "default";
  return `live_doc_drafts_${pid}`;
}

function loadUnsentDrafts() {
  try {
    const raw = sessionStorage.getItem(draftStorageKey());
    if (!raw) return { newText: "", replies: {} };
    const obj = JSON.parse(raw);
    return {
      newText: typeof obj.newText === "string" ? obj.newText : "",
      replies: obj.replies && typeof obj.replies === "object" ? obj.replies : {},
    };
  } catch {
    return { newText: "", replies: {} };
  }
}

function saveUnsentDrafts(patch) {
  const cur = loadUnsentDrafts();
  const next = {
    newText: patch.newText !== undefined ? patch.newText : cur.newText,
    replies: patch.replies !== undefined ? patch.replies : cur.replies,
  };
  try {
    sessionStorage.setItem(draftStorageKey(), JSON.stringify(next));
  } catch {
    // Ignore storage failures
  }
}

function clearReplyDraft(cid) {
  const cur = loadUnsentDrafts();
  if (cur.replies && Object.prototype.hasOwnProperty.call(cur.replies, cid)) {
    delete cur.replies[cid];
    saveUnsentDrafts({ replies: cur.replies });
  }
}

function applyCommentsSnapshot(data, verHeader) {
  const ver = parseInt(verHeader || "0", 10);
  if (Number.isFinite(ver) && ver > 0) {
    if (ver < state.appliedVersions.comments) {
      return false;
    }
    state.appliedVersions.comments = ver;
    if (ver > state.seenVersions.comments) {
      state.seenVersions.comments = ver;
    }
  }
  state.comments = Array.isArray(data) ? data : [];
  return true;
}

/**
 * Fetch authoritative /__comments when SSE reports a newer comments version.
 */
export async function fetchCommentsIfNewer() {
  try {
    const res = await fetch(`${state.apiBase}/__comments`, { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    const ver = res.headers.get("X-Comments-Version");
    if (applyCommentsSnapshot(data, ver)) {
      scheduleRender(DIRTY.COMMENTS);
    }
  } catch {
    // Transient network error; next SSE event will reconcile
  }
}

/**
 * Register geometry-neutral CSS Custom Highlights inside draftFrame.contentWindow.CSS.highlights.
 * Works identically on #__ld_source (Pages: Off) and every .ld-sheet-clone (Pages: On).
 */
export function refreshHighlights() {
  renderedRanges = [];
  const frame = getDraftFrame();
  const doc = getDraftDoc();
  const sourceEl = getDraftSource();
  const index = state.textIndex;
  if (!frame || !frame.contentWindow || !doc || !sourceEl || !index) return;

  const win = frame.contentWindow;
  const cssHighlights = win.CSS && win.CSS.highlights;
  const HighlightCtor = win.Highlight;
  if (!cssHighlights || typeof HighlightCtor !== "function") return;

  const buckets = {
    "ld-comment": [],
    "ld-comment-agent": [],
    "ld-comment-user": [],
    "ld-comment-resolved": [],
    "ld-comment-active": [],
  };

  // Determine target text-node arrays: either canonical source or every sheet clone.
  const targetNodeLists = [];
  if (state.pagesOn) {
    const clones = getSheetClones();
    for (let i = 0; i < clones.length; i++) {
      targetNodeLists.push(collectTextNodes(clones[i]));
    }
  } else {
    targetNodeLists.push(index.textNodes);
  }

  const visibleComments = getFilteredComments();
  for (let i = 0; i < visibleComments.length; i++) {
    const c = visibleComments[i];
    const match = resolveAnchor(index, c.quote, c.anchor, c.occurrence);
    if (!match) continue;

    let bucketKey = "ld-comment";
    if (c.id === state.activeCommentId) {
      bucketKey = "ld-comment-active";
    } else if (c.resolved) {
      bucketKey = "ld-comment-resolved";
    } else if ((c.role || "").toLowerCase() === "agent" || (c.author || "").toLowerCase() === "antigravity") {
      bucketKey = "ld-comment-agent";
    } else if ((c.role || "").toLowerCase() === "user") {
      bucketKey = "ld-comment-user";
    }

    for (let t = 0; t < targetNodeLists.length; t++) {
      const range = logicalRangeToDomRange(doc, targetNodeLists[t], index, match.start, match.end);
      if (!range) continue;
      buckets[bucketKey].push(range);
      renderedRanges.push({ commentId: c.id, range });
    }
  }

  Object.keys(buckets).forEach((name) => {
    const ranges = buckets[name];
    if (ranges.length > 0) {
      cssHighlights.set(name, new HighlightCtor(...ranges));
    } else {
      cssHighlights.delete(name);
    }
  });
}

function getFilteredComments() {
  const all = Array.isArray(state.comments) ? state.comments : [];
  if (state.commentFilter === "open") return all.filter((c) => !c.resolved);
  if (state.commentFilter === "resolved") return all.filter((c) => Boolean(c.resolved));
  return all;
}

function jumpToComment(comment) {
  state.activeCommentId = comment.id;
  refreshHighlights();
  renderCommentsListOnly();

  const sourceEl = getDraftSource();
  const doc = getDraftDoc();
  const index = state.textIndex;
  if (!sourceEl || !doc || !index) return;

  const match = resolveAnchor(index, comment.quote, comment.anchor, comment.occurrence);
  if (!match) return;
  const range = logicalRangeToDomRange(doc, index.textNodes, index, match.start, match.end);
  if (!range) return;

  const rect = range.getBoundingClientRect();
  if (!rect || (rect.width === 0 && rect.height === 0)) return;
  const docY = rect.top - sourceEl.getBoundingClientRect().top;
  scrollDocYIntoView(docY, "start", 110);
}

/**
 * Hit-test a click inside iframe#__draft_frame against registered highlight ranges.
 */
export function handleDraftClickForComment(e) {
  if (!renderedRanges.length) return;
  const x = e.clientX;
  const y = e.clientY;
  for (let i = renderedRanges.length - 1; i >= 0; i--) {
    const item = renderedRanges[i];
    const rects = item.range.getClientRects();
    for (let k = 0; k < rects.length; k++) {
      const r = rects[k];
      if (x >= r.left - 2 && x <= r.right + 2 && y >= r.top - 2 && y <= r.bottom + 2) {
        state.activeCommentId = item.commentId;
        refreshHighlights();
        renderCommentsListOnly();
        const card = document.querySelector(`.c-card[data-cid="${CSS.escape(item.commentId)}"]`);
        if (card) card.scrollIntoView({ block: "nearest" });
        return;
      }
    }
  }
}

/**
 * Position or hide the floating selection "Comment" trigger button.
 */
export function handleSelectionUpdate(snap) {
  const btn = document.getElementById("__selection_comment_btn");
  const frame = getDraftFrame();
  if (!btn || !frame) return;

  if (!snap || !snap.quote || !snap.boundingRectLocal || state.activeTab !== "work") {
    btn.style.display = "none";
    return;
  }

  const vpRect = rectToWorkspace(frame, snap.boundingRectLocal, null);
  if (!vpRect) {
    btn.style.display = "none";
    return;
  }

  btn.style.display = "inline-flex";
  const btnW = btn.offsetWidth || 104;
  const btnH = btn.offsetHeight || 34;
  const left = Math.max(8, Math.min(window.innerWidth - btnW - 8, vpRect.left + vpRect.width / 2 - btnW / 2));
  const top = vpRect.top - btnH - 8 >= 56 ? vpRect.top - btnH - 8 : Math.min(window.innerHeight - btnH - 8, vpRect.bottom + 8);
  btn.style.left = `${Math.round(left)}px`;
  btn.style.top = `${Math.round(top)}px`;
}

export function openNewCommentComposer(snap = null) {
  const box = document.getElementById("__new_comment_box");
  const quoteEl = document.getElementById("__new_comment_quote");
  const authorEl = document.getElementById("__new_comment_author");
  const textEl = document.getElementById("__new_comment_text");
  const errEl = document.getElementById("__new_comment_error");
  const selBtn = document.getElementById("__selection_comment_btn");
  if (!box || !textEl) return;

  if (!state.commentsOpen) {
    state.commentsOpen = true;
    scheduleRender(DIRTY.CHROME);
  }

  const chosen = snap || getSelectionSnapshot();
  pendingAnchor = chosen
    ? { quote: chosen.quote, anchor: chosen.quote, occurrence: chosen.occurrence }
    : { quote: "", anchor: "", occurrence: undefined };

  if (quoteEl) {
    if (pendingAnchor.quote) {
      quoteEl.textContent = `"${pendingAnchor.quote}"`;
      quoteEl.hidden = false;
    } else {
      quoteEl.textContent = "";
      quoteEl.hidden = true;
    }
  }
  if (authorEl) {
    authorEl.value = state.author || "Author";
  }
  const drafts = loadUnsentDrafts();
  if (!textEl.value && drafts.newText) {
    textEl.value = drafts.newText;
  }
  if (errEl) errEl.hidden = true;
  textEl.removeAttribute("aria-invalid");
  box.hidden = false;
  if (selBtn) selBtn.style.display = "none";
  textEl.focus();
}

function closeNewCommentComposer(clearText = false) {
  const box = document.getElementById("__new_comment_box");
  const textEl = document.getElementById("__new_comment_text");
  const errEl = document.getElementById("__new_comment_error");
  if (box) box.hidden = true;
  if (errEl) errEl.hidden = true;
  if (textEl) {
    textEl.removeAttribute("aria-invalid");
    if (clearText) {
      textEl.value = "";
      saveUnsentDrafts({ newText: "" });
    }
  }
  pendingAnchor = null;
}

async function submitNewComment() {
  const authorEl = document.getElementById("__new_comment_author");
  const textEl = document.getElementById("__new_comment_text");
  const errEl = document.getElementById("__new_comment_error");
  const submitBtn = document.getElementById("__new_comment_submit");
  if (!textEl) return;

  const content = textEl.value.trim();
  if (!content) {
    textEl.setAttribute("aria-invalid", "true");
    if (errEl) errEl.hidden = false;
    textEl.focus();
    return;
  }
  textEl.removeAttribute("aria-invalid");
  if (errEl) errEl.hidden = true;

  const payload = {
    author: (authorEl && authorEl.value.trim()) || state.author || "Author",
    content,
    quote: pendingAnchor ? pendingAnchor.quote : "",
    anchor: pendingAnchor ? pendingAnchor.anchor : "",
  };
  if (pendingAnchor && Number.isInteger(pendingAnchor.occurrence)) {
    payload.occurrence = pendingAnchor.occurrence;
  }

  if (submitBtn) submitBtn.disabled = true;
  try {
    const res = await fetch(`${state.apiBase}/__comments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      notify(err.error || "Could not post comment", "danger");
      return;
    }
    const data = await res.json();
    const ver = res.headers.get("X-Comments-Version");
    closeNewCommentComposer(true);
    applyCommentsSnapshot(data, ver);
    if (Array.isArray(data) && data.length > 0) {
      state.activeCommentId = data[data.length - 1].id;
    }
    renderComments();
    notify("Comment posted", "good");
  } catch {
    notify("Network error posting comment", "danger");
  } finally {
    if (submitBtn) submitBtn.disabled = false;
  }
}

async function submitReply(cid, content, inputEl) {
  const trimmed = content.trim();
  if (!trimmed) {
    if (inputEl) {
      inputEl.setAttribute("aria-invalid", "true");
      inputEl.focus();
    }
    return;
  }
  try {
    const res = await fetch(`${state.apiBase}/__comments/${encodeURIComponent(cid)}/reply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ author: state.author || "Author", content: trimmed }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      notify(err.error || "Could not add reply", "danger");
      return;
    }
    const data = await res.json();
    const ver = res.headers.get("X-Comments-Version");
    clearReplyDraft(cid);
    applyCommentsSnapshot(data, ver);
    renderComments();
    notify("Reply added", "good");
  } catch {
    notify("Network error adding reply", "danger");
  }
}

async function toggleResolveComment(cid) {
  const before = state.comments.find((c) => c.id === cid);
  const wasResolved = Boolean(before && before.resolved);
  try {
    const res = await fetch(`${state.apiBase}/__comments/${encodeURIComponent(cid)}/resolve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      notify(err.error || "Could not update comment", "danger");
      return;
    }
    const data = await res.json();
    const ver = res.headers.get("X-Comments-Version");
    applyCommentsSnapshot(data, ver);
    renderComments();
    notify(wasResolved ? "Comment reopened" : "Comment resolved", "good");
  } catch {
    notify("Network error updating comment", "danger");
  }
}

function promptDeleteComment(cid) {
  pendingDeleteId = cid;
  const dlg = document.getElementById("__confirm_delete_dialog");
  if (dlg && typeof dlg.showModal === "function") {
    dlg.showModal();
  }
}

async function confirmDeleteComment() {
  const cid = pendingDeleteId;
  pendingDeleteId = null;
  const dlg = document.getElementById("__confirm_delete_dialog");
  if (dlg && dlg.open) dlg.close();
  if (!cid) return;

  try {
    const res = await fetch(`${state.apiBase}/__comments/${encodeURIComponent(cid)}`, {
      method: "DELETE",
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      notify(err.error || "Could not delete comment", "danger");
      return;
    }
    const data = await res.json();
    const ver = res.headers.get("X-Comments-Version");
    clearReplyDraft(cid);
    if (state.activeCommentId === cid) state.activeCommentId = null;
    applyCommentsSnapshot(data, ver);
    renderComments();
    notify("Comment deleted", "neutral");
  } catch {
    notify("Network error deleting comment", "danger");
  }
}

function renderCommentsListOnly() {
  const listEl = document.getElementById("__comments_list");
  const countEl = document.getElementById("__comments_count");
  if (!listEl) return;

  const all = Array.isArray(state.comments) ? state.comments : [];
  const openCount = all.filter((c) => !c.resolved).length;
  if (countEl) {
    countEl.textContent = `${openCount} / ${all.length}`;
  }

  // Sync filter tab states
  document.querySelectorAll("#__comments_filters button[data-filter]").forEach((btn) => {
    const active = btn.dataset.filter === state.commentFilter;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
    btn.tabIndex = active ? 0 : -1;
  });

  const filtered = getFilteredComments();
  listEl.innerHTML = "";

  if (filtered.length === 0) {
    const empty = document.createElement("div");
    empty.className = "c-empty";
    empty.textContent =
      state.commentFilter === "open"
        ? "No open comments. Select text to add one."
        : state.commentFilter === "resolved"
          ? "No resolved comments."
          : "No comments yet. Select text to add one.";
    listEl.appendChild(empty);
    return;
  }

  const savedDrafts = loadUnsentDrafts();

  for (let i = 0; i < filtered.length; i++) {
    const c = filtered[i];
    const card = document.createElement("article");
    card.className = `c-card${c.resolved ? " resolved" : ""}${c.id === state.activeCommentId ? " active" : ""}`;
    card.dataset.cid = c.id;

    card.addEventListener("click", (e) => {
      if (e.target.closest("button, textarea, input, form")) return;
      jumpToComment(c);
    });

    const meta = document.createElement("div");
    meta.className = "c-meta";
    const authorSpan = document.createElement("span");
    authorSpan.className = "c-author";
    authorSpan.textContent = c.author || "Author";
    meta.appendChild(authorSpan);
    if (c.resolved) {
      const badge = document.createElement("span");
      badge.className = "__dg_badge __dg_badge-nominal";
      badge.textContent = "Resolved";
      meta.appendChild(badge);
    }
    card.appendChild(meta);

    if (c.quote) {
      const q = document.createElement("div");
      q.className = "c-quote";
      q.textContent = `"${c.quote}"`;
      card.appendChild(q);
    }

    if (c.note) {
      const note = document.createElement("div");
      note.className = "c-note";
      note.textContent = c.note;
      card.appendChild(note);
    }

    const body = document.createElement("div");
    body.className = "c-body";
    body.textContent = c.content || "";
    card.appendChild(body);

    const replies = Array.isArray(c.replies) ? c.replies : [];
    if (replies.length > 0) {
      const repliesBox = document.createElement("div");
      repliesBox.className = "c-replies";
      replies.forEach((r) => {
        const rEl = document.createElement("div");
        rEl.className = "c-reply";
        const ra = document.createElement("div");
        ra.className = "c-reply-author";
        ra.textContent = r.author || "Author";
        const rb = document.createElement("div");
        rb.className = "c-body";
        rb.textContent = r.content || "";
        rEl.appendChild(ra);
        rEl.appendChild(rb);
        repliesBox.appendChild(rEl);
      });
      card.appendChild(repliesBox);
    }

    const actions = document.createElement("div");
    actions.className = "c-actions";

    const replyBtn = document.createElement("button");
    replyBtn.type = "button";
    replyBtn.className = "__dg_btn __dg_btn-compact __dg_btn-quiet c-reply-btn";
    replyBtn.dataset.action = "reply";
    replyBtn.textContent = "Reply";

    const resolveBtn = document.createElement("button");
    resolveBtn.type = "button";
    resolveBtn.className = "__dg_btn __dg_btn-compact __dg_btn-secondary c-resolve-btn";
    resolveBtn.dataset.action = "resolve";
    resolveBtn.textContent = c.resolved ? "Reopen" : "Resolve";
    resolveBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleResolveComment(c.id);
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "__dg_btn __dg_btn-compact __dg_btn-danger c-delete-btn";
    delBtn.dataset.action = "delete";
    delBtn.textContent = "Delete";
    delBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      promptDeleteComment(c.id);
    });

    actions.appendChild(replyBtn);
    actions.appendChild(resolveBtn);
    actions.appendChild(delBtn);
    card.appendChild(actions);

    // Inline reply composer (restored automatically if an unsent reply draft exists)
    const replyForm = document.createElement("div");
    replyForm.className = "c-reply-form";
    const existingReplyDraft = savedDrafts.replies[c.id] || "";
    replyForm.hidden = !existingReplyDraft;

    const replyTa = document.createElement("textarea");
    replyTa.className = "__dg_textarea c-reply-input";
    replyTa.rows = 2;
    replyTa.placeholder = "Write a reply... (Ctrl+Enter to send)";
    replyTa.value = existingReplyDraft;
    replyTa.addEventListener("input", () => {
      replyTa.removeAttribute("aria-invalid");
      const cur = loadUnsentDrafts();
      cur.replies[c.id] = replyTa.value;
      saveUnsentDrafts({ replies: cur.replies });
    });
    replyTa.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        submitReply(c.id, replyTa.value, replyTa);
      } else if (e.key === "Escape") {
        e.preventDefault();
        replyForm.hidden = true;
      }
    });

    const formBtns = document.createElement("div");
    formBtns.className = "c-form-btns";

    const cancelReply = document.createElement("button");
    cancelReply.type = "button";
    cancelReply.className = "__dg_btn __dg_btn-compact __dg_btn-secondary";
    cancelReply.textContent = "Cancel";
    cancelReply.addEventListener("click", (e) => {
      e.stopPropagation();
      replyForm.hidden = true;
      replyTa.value = "";
      clearReplyDraft(c.id);
    });

    const sendReply = document.createElement("button");
    sendReply.type = "button";
    sendReply.className = "__dg_btn __dg_btn-compact __dg_btn-primary c-reply-submit";
    sendReply.textContent = "Reply";
    sendReply.addEventListener("click", (e) => {
      e.stopPropagation();
      submitReply(c.id, replyTa.value, replyTa);
    });

    formBtns.appendChild(cancelReply);
    formBtns.appendChild(sendReply);
    replyForm.appendChild(replyTa);
    replyForm.appendChild(formBtns);
    card.appendChild(replyForm);

    replyBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      replyForm.hidden = !replyForm.hidden;
      if (!replyForm.hidden) replyTa.focus();
    });

    listEl.appendChild(card);
  }
}

export function renderComments() {
  renderCommentsListOnly();
  refreshHighlights();
}

export function initCommentsUi() {
  const filtersEl = document.getElementById("__comments_filters");
  if (filtersEl) {
    const btns = Array.from(filtersEl.querySelectorAll("button[data-filter]"));
    btns.forEach((btn, idx) => {
      btn.addEventListener("click", () => {
        state.commentFilter = btn.dataset.filter;
        saveProjectSession();
        scheduleRender(DIRTY.COMMENTS);
      });
      btn.addEventListener("keydown", (e) => {
        let nextIdx = -1;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % btns.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + btns.length) % btns.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = btns.length - 1;
        if (nextIdx >= 0) {
          e.preventDefault();
          btns[nextIdx].focus();
          btns[nextIdx].click();
        }
      });
    });
  }

  const selBtn = document.getElementById("__selection_comment_btn");
  if (selBtn) {
    selBtn.addEventListener("mousedown", (e) => e.preventDefault());
    selBtn.addEventListener("click", () => {
      openNewCommentComposer(getSelectionSnapshot());
    });
  }

  const newText = document.getElementById("__new_comment_text");
  if (newText) {
    newText.addEventListener("input", () => {
      newText.removeAttribute("aria-invalid");
      const errEl = document.getElementById("__new_comment_error");
      if (errEl) errEl.hidden = true;
      saveUnsentDrafts({ newText: newText.value });
    });
    newText.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        submitNewComment();
      } else if (e.key === "Escape") {
        e.preventDefault();
        closeNewCommentComposer(false);
      }
    });
  }

  const cancelBtn = document.getElementById("__new_comment_cancel");
  if (cancelBtn) {
    cancelBtn.addEventListener("click", () => closeNewCommentComposer(true));
  }

  const submitBtn = document.getElementById("__new_comment_submit");
  if (submitBtn) {
    submitBtn.addEventListener("click", submitNewComment);
  }

  const confirmDelBtn = document.getElementById("__confirm_delete_btn");
  if (confirmDelBtn) {
    confirmDelBtn.addEventListener("click", confirmDeleteComment);
  }
}
