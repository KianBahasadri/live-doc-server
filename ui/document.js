/**
 * Draft iframe lifecycle, intrinsic auto-height, five-stage pagination layout,
 * section word-count brackets, word-count HUD, diff navigation, and clean printing.
 */

import { computePageSlices, mapDocYToSheetY, sheetYToDocY } from "./pagination.js";
import { buildTextIndex, getSectionWordCounts, selectionToAnchor } from "./text_index.js";
import {
  DIRTY,
  getDocLoadKey,
  getLoadingDocId,
  scheduleRender,
  setLoadingDocId,
  state,
} from "./store.js";
import {
  CANVAS_PAD,
  applyDraftFrameWidth,
  applyDraftZoomBox,
  computeDraftGeometry,
} from "./zoom.js";

const STRUCTURAL_CONTAINERS = new Set([
  "MAIN", "SECTION", "ARTICLE", "DIV", "HEADER", "FOOTER", "ASIDE", "NAV",
  "FIGURE", "UL", "OL", "DL", "TABLE", "THEAD", "TBODY", "TFOOT", "FORM", "FIELDSET",
]);

const HEADING_TAGS = new Set(["H1", "H2", "H3", "H4", "H5", "H6"]);
const REPLACED_TAGS = new Set(["IMG", "SVG", "CANVAS", "VIDEO", "AUDIO", "IFRAME", "OBJECT", "HR"]);
const INLINE_REPLACED_TAGS = new Set(["IMG", "SVG", "CANVAS", "INPUT", "BUTTON", "SELECT", "TEXTAREA"]);
const SKIP_ATOM_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);

let sourceEl = null;
let sheetClones = [];
let selectionSnap = null;
let sourceResizeObserver = null;
let sourceResizeCount = 0;
let pendingScrollDocY = null;
let pendingJumpToDiff = false;

const hooks = {
  onSelectionChange: null,
  onDraftClick: null,
  onShortcutKey: null,
  onSheetsUpdated: null,
  onDiffFocusChanged: null,
};

export function requestJumpToFirstDiff(flag = true) {
  pendingJumpToDiff = Boolean(flag);
  if (pendingJumpToDiff) {
    pendingScrollDocY = null;
  }
}

export function registerDocumentHooks(nextHooks) {
  Object.assign(hooks, nextHooks || {});
}

export function getDraftFrame() {
  return document.getElementById("__draft_frame");
}

export function getDraftDoc() {
  const frame = getDraftFrame();
  return frame ? frame.contentDocument : null;
}

export function getDraftSource() {
  return sourceEl;
}

export function getSheetClones() {
  return sheetClones;
}

export function getSelectionSnapshot() {
  return selectionSnap;
}

export function clearSelectionSnapshot() {
  selectionSnap = null;
  updateWordCountHud();
}

export function buildDocUrl({ rev, view, exportMode = false, cacheBust = false } = {}) {
  const params = new URLSearchParams();
  params.set("rev", rev || state.revision || "latest");
  params.set("view", view || state.viewMode || "diff");
  params.set("theme", state.resolvedTheme || "light");
  const p = state.printPrefs || { paper: "letter", font: "default", size: null, line: null, margin: 1.0 };
  params.set("paper", p.paper || "letter");
  params.set("font", p.font || "default");
  params.set("margin", String(p.margin ?? 1.0));
  if (p.size !== null && p.size !== undefined) params.set("size", String(p.size));
  if (p.line !== null && p.line !== undefined) params.set("line", String(p.line));
  if (exportMode) params.set("export", "1");
  if (cacheBust) params.set("v", String(state.seenVersions.doc || 1));
  return `${state.apiBase}/__doc?${params.toString()}`;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function getCurrentMarginPx() {
  const m = Number(state.printPrefs && state.printPrefs.margin);
  return Math.round((Number.isFinite(m) ? m : 1.0) * 96);
}

function getZoomBoxTopInScroll(docScroll, zoomBox) {
  if (!docScroll || !zoomBox) return 24;
  return zoomBox.getBoundingClientRect().top - docScroll.getBoundingClientRect().top + docScroll.scrollTop;
}

function captureCurrentScrollDocY() {
  const docScroll = document.getElementById("__doc_scroll");
  const zoomBox = document.getElementById("__zoom_box");
  if (!docScroll || !sourceEl) return null;
  const s = state.effectiveScale || 1;
  const boxTop = zoomBox ? getZoomBoxTopInScroll(docScroll, zoomBox) : 24;
  const unscaledScroll = Math.max(0, (docScroll.scrollTop - boxTop) / s);
  if (state.pagesOn && state.slices.length > 0) {
    return sheetYToDocY(unscaledScroll, state.slices, state.sheetTops, getCurrentMarginPx());
  }
  return unscaledScroll;
}

export function scrollDocYIntoView(docY, affinity = "start", offsetPx = 80) {
  const docScroll = document.getElementById("__doc_scroll");
  const zoomBox = document.getElementById("__zoom_box");
  if (!docScroll || !zoomBox) return;
  const marginPx = getCurrentMarginPx();
  const targetUnscaledY = state.pagesOn
    ? mapDocYToSheetY(docY, state.slices, state.sheetTops, marginPx, affinity)
    : docY;
  const targetScaledY = getZoomBoxTopInScroll(docScroll, zoomBox) + targetUnscaledY * (state.effectiveScale || 1);
  docScroll.scrollTo({ top: Math.max(0, targetScaledY - offsetPx), behavior: "auto" });
}

function collectDiffHunks(rootEl) {
  if (!rootEl) return [];
  const raw = Array.from(rootEl.querySelectorAll("ins.__diff_add, del.__diff_del"));
  const hunks = [];
  for (let i = 0; i < raw.length; i++) {
    const el = raw[i];
    if (hunks.length > 0) {
      const prev = hunks[hunks.length - 1];
      if (
        prev.el.parentElement === el.parentElement &&
        Math.abs(el.getBoundingClientRect().top - prev.el.getBoundingClientRect().top) < 28
      ) {
        if (!prev.pairedEl && el.tagName === "INS" && prev.el.tagName === "DEL") {
          prev.pairedEl = el;
        }
        continue;
      }
    }
    hunks.push({ el, pairedEl: null });
  }
  return hunks;
}

function handleDraftSelectionEvent() {
  const doc = getDraftDoc();
  if (!doc || !sourceEl || !state.textIndex) {
    selectionSnap = null;
    updateWordCountHud();
    if (hooks.onSelectionChange) hooks.onSelectionChange(null);
    return;
  }
  selectionSnap = selectionToAnchor(doc, sourceEl, state.textIndex, state.pagesOn);
  updateWordCountHud();
  if (hooks.onSelectionChange) hooks.onSelectionChange(selectionSnap);
}

function bindDraftFrameListeners(doc) {
  const onSel = () => handleDraftSelectionEvent();
  doc.addEventListener("selectionchange", onSel);
  doc.addEventListener("mouseup", () => setTimeout(onSel, 0));
  doc.addEventListener("keyup", onSel);

  doc.addEventListener("copy", (e) => {
    if (!state.pagesOn) return;
    const snap = selectionToAnchor(doc, sourceEl, state.textIndex, true);
    if (snap && snap.quote && e.clipboardData) {
      e.clipboardData.setData("text/plain", snap.quote);
      e.preventDefault();
    }
  });

  doc.addEventListener("click", (e) => {
    const target = e.target && e.target.nodeType === Node.ELEMENT_NODE
      ? e.target
      : (e.target && e.target.parentElement);
    const link = target ? target.closest("a[href]") : null;
    if (link) {
      const href = (link.getAttribute("href") || "").trim();
      if (href.startsWith("#")) {
        e.preventDefault();
        const id = decodeURIComponent(href.slice(1));
        if (id && sourceEl) {
          const anchorTarget =
            sourceEl.querySelector(`[id="${CSS.escape(id)}"]`) ||
            sourceEl.querySelector(`[name="${CSS.escape(id)}"]`);
          if (anchorTarget) {
            const topY = anchorTarget.getBoundingClientRect().top - sourceEl.getBoundingClientRect().top;
            scrollDocYIntoView(topY, "start", 48);
          }
        }
        return;
      }
      if (/^https?:/i.test(href)) {
        e.preventDefault();
        window.open(link.href, "_blank", "noopener,noreferrer");
        return;
      }
    }
    if (hooks.onDraftClick) hooks.onDraftClick(e);
  });

  const win = doc.defaultView;
  if (win) {
    win.addEventListener(
      "keydown",
      (e) => {
        if (hooks.onShortcutKey) hooks.onShortcutKey(e);
      },
      true
    );
  } else {
    doc.addEventListener(
      "keydown",
      (e) => {
        if (hooks.onShortcutKey) hooks.onShortcutKey(e);
      },
      true
    );
  }
}

function wrapSourceContainer(doc) {
  let existing = doc.getElementById("__ld_source");
  if (!existing) {
    existing = doc.createElement("div");
    existing.id = "__ld_source";
    while (doc.body.firstChild) {
      existing.appendChild(doc.body.firstChild);
    }
    doc.body.appendChild(existing);
  }
  const hasMain = Boolean(existing.querySelector(":scope > main"));
  existing.classList.toggle("ld-no-main", !hasMain);
  return existing;
}

function attachSourceResizeObserver(doc, loadId) {
  if (sourceResizeObserver) {
    sourceResizeObserver.disconnect();
    sourceResizeObserver = null;
  }
  const win = doc.defaultView;
  if (!win || typeof win.ResizeObserver === "undefined" || !sourceEl) return;
  let lastH = Math.round(sourceEl.getBoundingClientRect().height);
  sourceResizeCount = 0;
  sourceResizeObserver = new win.ResizeObserver(() => {
    if (loadId !== state.docLoadId || getLoadingDocId() !== null || !sourceEl) return;
    if (sourceResizeCount >= 12) return;
    const nextH = Math.round(sourceEl.getBoundingClientRect().height);
    if (Math.abs(nextH - lastH) <= 1) return;
    lastH = nextH;
    sourceResizeCount += 1;
    scheduleRender(DIRTY.LAYOUT);
  });
  sourceResizeObserver.observe(sourceEl);
}

/**
 * Load (or reload) the draft document into iframe#__draft_frame.
 */
export function loadDraft() {
  const frame = getDraftFrame();
  if (!frame) return;

  const loadKey = getDocLoadKey();
  if (loadKey === state.loadedDocKey && sourceEl && frame.contentDocument) {
    return;
  }

  pendingScrollDocY = pendingJumpToDiff ? null : captureCurrentScrollDocY();
  state.docLoadId += 1;
  const loadId = state.docLoadId;
  setLoadingDocId(loadId);
  selectionSnap = null;
  sheetClones = [];

  if (sourceResizeObserver) {
    sourceResizeObserver.disconnect();
    sourceResizeObserver = null;
  }

  const url = buildDocUrl({ rev: state.revision, view: state.viewMode, exportMode: false, cacheBust: true });

  const onLoad = async () => {
    if (loadId !== state.docLoadId) return;
    const doc = frame.contentDocument;
    if (!doc || !doc.body) {
      if (getLoadingDocId() === loadId) setLoadingDocId(null);
      return;
    }

    doc.documentElement.dataset.theme = state.resolvedTheme;
    doc.documentElement.classList.add("ld-preview");

    const metaSnap = doc.querySelector('meta[name="ld-snapshot-id"]');
    const snapId = metaSnap ? (metaSnap.getAttribute("content") || "") : "";

    // Force eager loading on images and await fonts + images with a 3s ceiling.
    const imgs = Array.from(doc.querySelectorAll("img"));
    const imgPromises = imgs.map((img) => {
      img.loading = "eager";
      if (img.complete) return Promise.resolve();
      return new Promise((resolve) => {
        img.addEventListener("load", resolve, { once: true });
        img.addEventListener("error", resolve, { once: true });
      });
    });
    const fontsReady = doc.fonts && doc.fonts.ready ? doc.fonts.ready.catch(() => {}) : Promise.resolve();
    await Promise.race([Promise.all([fontsReady, ...imgPromises]), sleep(3000)]);

    if (loadId !== state.docLoadId) return;

    sourceEl = wrapSourceContainer(doc);
    state.loadedDocKey = loadKey;
    state.loadedSnapshotId = snapId;
    state.appliedVersions.doc = state.seenVersions.doc;
    state.textIndex = buildTextIndex(sourceEl);
    state.diffHunks = collectDiffHunks(sourceEl);
    state.activeDiffIdx = 0;

    bindDraftFrameListeners(doc);
    attachSourceResizeObserver(doc, loadId);

    setLoadingDocId(null);
    scheduleRender(DIRTY.LAYOUT | DIRTY.COMMENTS | DIRTY.CHROME);
  };

  frame.onload = onLoad;
  // Use location.replace() so draft reloads and SPA project switches never pollute browser Back history.
  try {
    if (frame.contentWindow && frame.contentWindow.location) {
      frame.contentWindow.location.replace(url);
    } else {
      frame.src = url;
    }
  } catch {
    frame.src = url;
  }
}

function isBreakAfterAvoid(cs) {
  if (!cs) return false;
  return cs.breakAfter === "avoid" || cs.pageBreakAfter === "avoid";
}

function isBreakInsideAvoid(cs) {
  if (!cs) return false;
  return cs.breakInside === "avoid" || cs.pageBreakInside === "avoid";
}

function hasPaintedBox(cs) {
  if (!cs) return false;
  const bg = cs.backgroundColor || "";
  const hasBg = bg && bg !== "rgba(0, 0, 0, 0)" && bg !== "transparent";
  const hasBorder =
    parseFloat(cs.borderTopWidth) > 0 ||
    parseFloat(cs.borderRightWidth) > 0 ||
    parseFloat(cs.borderBottomWidth) > 0 ||
    parseFloat(cs.borderLeftWidth) > 0;
  const hasImgBg = cs.backgroundImage && cs.backgroundImage !== "none";
  return Boolean(hasBg || hasBorder || hasImgBg);
}

function hasVisibleDescendantContent(el) {
  if ((el.textContent || "").trim().length > 0) return true;
  if (el.querySelector("img, svg, canvas, video, audio, hr:not(.page-break)")) return true;
  return false;
}

function extractLineAtoms(el, baseTop, groupId, trailingKeepWithNext, doc) {
  const rects = [];
  const win = doc.defaultView;

  function collectInlineRects(node) {
    if (!node) return;
    if (node.nodeType === Node.TEXT_NODE) {
      if (!node.nodeValue || !node.nodeValue.trim()) return;
      const range = doc.createRange();
      range.selectNodeContents(node);
      const clientRects = range.getClientRects();
      for (let i = 0; i < clientRects.length; i++) {
        const r = clientRects[i];
        if (r.width > 0.5 && r.height > 0.5) {
          rects.push({ top: r.top, bottom: r.bottom, height: r.height });
        }
      }
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    if (SKIP_ATOM_TAGS.has(node.tagName) || node.hidden) return;
    const cs = win ? win.getComputedStyle(node) : null;
    if (cs && cs.display === "none") return;

    if (INLINE_REPLACED_TAGS.has(node.tagName) || (cs && cs.display === "inline-block")) {
      const r = node.getBoundingClientRect();
      if (r.width > 0.5 && r.height > 0.5) {
        rects.push({ top: r.top, bottom: r.bottom, height: r.height });
      }
      return;
    }
    for (let ch = node.firstChild; ch; ch = ch.nextSibling) {
      collectInlineRects(ch);
    }
  }

  collectInlineRects(el);
  if (rects.length === 0) return [];

  rects.sort((a, b) => ((a.top + a.bottom) / 2) - ((b.top + b.bottom) / 2));

  const lines = [];
  for (let i = 0; i < rects.length; i++) {
    const r = rects[i];
    const mid = (r.top + r.bottom) / 2;
    const prev = lines.length > 0 ? lines[lines.length - 1] : null;
    const tol = prev ? Math.max(4, Math.min(r.height, prev.avgH) * 0.55) : 0;
    if (prev && Math.abs(mid - prev.midY) <= tol) {
      prev.minTop = Math.min(prev.minTop, r.top);
      prev.maxBottom = Math.max(prev.maxBottom, r.bottom);
      prev.count += 1;
      prev.midSum += mid;
      prev.midY = prev.midSum / prev.count;
      prev.hSum += r.height;
      prev.avgH = prev.hSum / prev.count;
    } else {
      lines.push({
        minTop: r.top,
        maxBottom: r.bottom,
        midY: mid,
        midSum: mid,
        hSum: r.height,
        avgH: r.height,
        count: 1,
      });
    }
  }

  const elRect = el.getBoundingClientRect();
  return lines.map((ln, idx) => {
    let topAbs = ln.minTop;
    let botAbs = ln.maxBottom;
    if (idx === 0) {
      topAbs = Math.min(topAbs, elRect.top);
    } else {
      topAbs = Math.min(topAbs, (lines[idx - 1].maxBottom + ln.minTop) / 2);
    }
    if (idx === lines.length - 1) {
      botAbs = Math.max(botAbs, elRect.bottom);
    } else {
      botAbs = Math.max(botAbs, (ln.maxBottom + lines[idx + 1].minTop) / 2);
    }
    return {
      top: topAbs - baseTop,
      bottom: botAbs - baseTop,
      forcedBreak: false,
      keepWithNext: idx === lines.length - 1 && trailingKeepWithNext,
      hasContent: true,
      groupId,
      groupLen: lines.length,
      lineIndex: idx,
    };
  });
}

function collectAtoms(rootEl, baseTop, cap, doc) {
  const atoms = [];
  const win = doc.defaultView;
  let nextGroupId = 1;

  function hasBlockChild(el) {
    for (let ch = el.firstElementChild; ch; ch = ch.nextElementSibling) {
      if (SKIP_ATOM_TAGS.has(ch.tagName) || ch.hidden) continue;
      if (ch.tagName === "HR" && ch.classList.contains("page-break")) return true;
      const cs = win ? win.getComputedStyle(ch) : null;
      if (cs && cs.display === "none") continue;
      if (
        STRUCTURAL_CONTAINERS.has(ch.tagName) ||
        HEADING_TAGS.has(ch.tagName) ||
        ch.tagName === "P" ||
        ch.tagName === "BLOCKQUOTE" ||
        ch.tagName === "PRE" ||
        ch.tagName === "LI" ||
        ch.tagName === "TR" ||
        (cs && cs.display !== "inline" && cs.display !== "contents")
      ) {
        return true;
      }
    }
    return false;
  }

  function walkChildren(parentEl) {
    for (let node = parentEl.firstChild; node; node = node.nextSibling) {
      if (node.nodeType === Node.TEXT_NODE) {
        if (node.nodeValue && node.nodeValue.trim()) {
          const range = doc.createRange();
          range.selectNodeContents(node);
          const crs = range.getClientRects();
          const gid = nextGroupId++;
          const rawRects = [];
          for (let k = 0; k < crs.length; k++) {
            const r = crs[k];
            if (r.width > 0.5 && r.height > 0.5) rawRects.push(r);
          }
          rawRects.forEach((r, idx) => {
            atoms.push({
              top: r.top - baseTop,
              bottom: r.bottom - baseTop,
              forcedBreak: false,
              keepWithNext: false,
              hasContent: true,
              groupId: gid,
              groupLen: rawRects.length,
              lineIndex: idx,
            });
          });
        }
        continue;
      }
      if (node.nodeType === Node.ELEMENT_NODE) {
        visitElement(node);
      }
    }
  }

  function visitElement(el) {
    if (SKIP_ATOM_TAGS.has(el.tagName) || el.hidden) return;
    const cs = win ? win.getComputedStyle(el) : null;
    if (cs && cs.display === "none") return;

    const rect = el.getBoundingClientRect();
    const top = rect.top - baseTop;
    const bottom = rect.bottom - baseTop;
    const h = rect.height;

    if (el.tagName === "HR" && el.classList.contains("page-break")) {
      atoms.push({ forcedBreak: true, top, bottom: top });
      return;
    }

    if (h <= 0.1 && el.children.length === 0) return;

    const keepNext = isBreakAfterAvoid(cs);

    // Headings stay atomic and keep-with-next when they fit on one page.
    if (HEADING_TAGS.has(el.tagName)) {
      if (h <= cap + 0.5) {
        atoms.push({ top, bottom, forcedBreak: false, keepWithNext: true, hasContent: true });
      } else {
        const lineAtoms = extractLineAtoms(el, baseTop, nextGroupId++, true, doc);
        if (lineAtoms.length) atoms.push(...lineAtoms);
        else atoms.push({ top, bottom, forcedBreak: false, keepWithNext: true, hasContent: true });
      }
      return;
    }

    // Standalone replaced elements (img, svg, canvas, video, plain hr).
    if (REPLACED_TAGS.has(el.tagName)) {
      atoms.push({ top, bottom, forcedBreak: false, keepWithNext: keepNext, hasContent: true });
      return;
    }

    const disp = cs ? cs.display : "";
    const isGridOrRowFlex =
      disp === "grid" ||
      disp === "inline-grid" ||
      ((disp === "flex" || disp === "inline-flex") && cs && cs.flexDirection.startsWith("row"));

    // Atomic grids, row-flex rows, table rows, and break-inside: avoid blocks that fit within cap.
    if (
      (isGridOrRowFlex || el.tagName === "TR" || isBreakInsideAvoid(cs)) &&
      h > 0.1 &&
      h <= cap + 0.5 &&
      !el.querySelector("hr.page-break")
    ) {
      const hasContent = hasVisibleDescendantContent(el) || hasPaintedBox(cs);
      atoms.push({ top, bottom, forcedBreak: false, keepWithNext: keepNext, hasContent });
      return;
    }

    // Recurse into structural containers or any element with block children.
    if (STRUCTURAL_CONTAINERS.has(el.tagName) || hasBlockChild(el)) {
      if (el.childNodes.length === 0) {
        atoms.push({ top, bottom, forcedBreak: false, keepWithNext: false, hasContent: hasPaintedBox(cs) });
        return;
      }
      const beforeCount = atoms.length;
      walkChildren(el);
      if (atoms.length === beforeCount && h > 0.1) {
        atoms.push({ top, bottom, forcedBreak: false, keepWithNext: false, hasContent: hasPaintedBox(cs) });
      }
      return;
    }

    // Leaf text/inline blocks (p, li, dt, dd, blockquote, pre, leaf div, etc.).
    const lineAtoms = extractLineAtoms(el, baseTop, nextGroupId++, keepNext, doc);
    if (lineAtoms.length > 0) {
      atoms.push(...lineAtoms);
      return;
    }

    if (h > 0.1) {
      atoms.push({
        top,
        bottom,
        forcedBreak: false,
        keepWithNext: keepNext,
        hasContent: hasVisibleDescendantContent(el) || hasPaintedBox(cs),
      });
    }
  }

  walkChildren(rootEl);
  return atoms;
}

function applyPrintTokensToIframe(doc) {
  const root = doc.documentElement;
  const cfg = state.printConfig || {
    papers: { letter: { w: 816, h: 1056 } },
    fonts: { default: { stack: null } },
  };
  const prefs = state.printPrefs || { paper: "letter", font: "default", size: null, line: null, margin: 1.0 };
  const paper = (cfg.papers && cfg.papers[prefs.paper]) || { w: 816, h: 1056 };
  const marginPx = getCurrentMarginPx();
  const contentW = Math.max(200, paper.w - 2 * marginPx);
  const pageContentH = Math.max(200, paper.h - 2 * marginPx);

  root.style.setProperty("--ld-page-w", `${paper.w}px`);
  root.style.setProperty("--ld-page-h", `${paper.h}px`);
  root.style.setProperty("--ld-page-margin", `${marginPx}px`);
  root.style.setProperty("--ld-content-w", `${contentW}px`);
  root.style.setProperty("--ld-canvas-pad", `${CANVAS_PAD}px`);

  const fontSpec = cfg.fonts && cfg.fonts[prefs.font];
  if (fontSpec && fontSpec.stack) {
    root.dataset.ldFont = prefs.font;
    root.style.setProperty("--ld-doc-font", fontSpec.stack);
  } else {
    delete root.dataset.ldFont;
    root.style.removeProperty("--ld-doc-font");
  }

  if (prefs.size !== null && prefs.size !== undefined) {
    root.dataset.ldSize = String(prefs.size);
    root.style.setProperty("--ld-doc-size", `${prefs.size}pt`);
  } else {
    delete root.dataset.ldSize;
    root.style.removeProperty("--ld-doc-size");
  }

  if (prefs.line !== null && prefs.line !== undefined) {
    root.dataset.ldLine = String(prefs.line);
    root.style.setProperty("--ld-doc-line", String(prefs.line));
  } else {
    delete root.dataset.ldLine;
    root.style.removeProperty("--ld-doc-line");
  }

  return { paper, marginPx, contentW, pageContentH };
}

/**
 * Five-stage draft layout pipeline (Pages: Off flow mode and Pages: On exact four-box mode).
 */
export function layoutDraft() {
  if (getLoadingDocId() !== null) return;
  const frame = getDraftFrame();
  const doc = frame ? frame.contentDocument : null;
  if (!frame || !doc || !sourceEl) return;

  const docScroll = document.getElementById("__doc_scroll");
  const zoomBox = document.getElementById("__zoom_box");
  const zoomSurface = document.getElementById("__zoom_surface");

  const { paper, marginPx, pageContentH } = applyPrintTokensToIframe(doc);

  doc.documentElement.classList.add("ld-preview");
  doc.documentElement.classList.toggle("ld-pages", state.pagesOn);
  doc.documentElement.classList.toggle("ld-flow", !state.pagesOn);

  const hasBrackets = Boolean(sourceEl.querySelector("[data-word-max], [data-word-limit]"));
  const docStage = document.getElementById("__doc_stage");
  if (docStage) docStage.classList.toggle("has-brackets", hasBrackets);
  const geom = computeDraftGeometry(docScroll, hasBrackets);
  applyDraftFrameWidth(frame, zoomSurface, geom.frameW, geom.scale);

  const existingSheets = doc.body.querySelector(".ld-sheets");

  if (!state.pagesOn) {
    if (existingSheets) existingSheets.remove();
    sourceEl.removeAttribute("aria-hidden");
    sheetClones = [];
    state.slices = [];
    state.sheetTops = [];

    // Rebuild TextIndex in case width/media queries changed visibility
    state.textIndex = buildTextIndex(sourceEl);
    state.diffHunks = collectDiffHunks(sourceEl);

    // Measure intrinsic height of #__ld_source (display: flow-root, zero outer margins)
    const unscaledH = Math.ceil(sourceEl.getBoundingClientRect().height);
    applyDraftZoomBox(zoomBox, zoomSurface, geom.frameW, unscaledH, geom.scale);
  } else {
    sourceEl.setAttribute("aria-hidden", "true");
    if (existingSheets) existingSheets.remove();

    // Force layout on borderless #__ld_source at exact var(--ld-content-w)
    const sourceRect = sourceEl.getBoundingClientRect();
    const totalContentH = sourceRect.height;

    state.textIndex = buildTextIndex(sourceEl);
    state.diffHunks = collectDiffHunks(sourceEl);

    const atoms = collectAtoms(sourceEl, sourceRect.top, pageContentH, doc);
    const slices = computePageSlices(atoms, pageContentH, totalContentH);

    const sheetsContainer = doc.createElement("div");
    sheetsContainer.className = "ld-sheets";
    const clones = [];

    for (let idx = 0; idx < slices.length; idx++) {
      const s = slices[idx];
      const sheet = doc.createElement("div");
      sheet.className = "ld-sheet";
      sheet.dataset.page = String(idx + 1);
      sheet.dataset.sliceStart = String(s.startY);
      sheet.dataset.sliceEnd = String(s.endY);

      const viewport = doc.createElement("div");
      viewport.className = "ld-sheet-viewport";
      viewport.style.height = `${Math.max(0, s.endY - s.startY).toFixed(3)}px`;

      const clone = sourceEl.cloneNode(true);
      clone.removeAttribute("id");
      clone.removeAttribute("aria-hidden");
      clone.className = "ld-sheet-clone";
      clone.style.transform = `translateY(${(-s.startY).toFixed(3)}px)`;

      viewport.appendChild(clone);
      sheet.appendChild(viewport);

      const footer = doc.createElement("div");
      footer.className = "ld-sheet-footer";
      footer.textContent = `Page ${idx + 1} / ${slices.length}`;
      sheet.appendChild(footer);

      sheetsContainer.appendChild(sheet);
      clones.push(clone);
    }

    doc.body.appendChild(sheetsContainer);
    sheetClones = clones;

    const bodyTop = doc.body.getBoundingClientRect().top;
    const sheetEls = Array.from(sheetsContainer.querySelectorAll(".ld-sheet"));
    const sheetTops = sheetEls.map((sh) => sh.getBoundingClientRect().top - bodyTop);

    state.slices = slices;
    state.sheetTops = sheetTops;

    const unscaledH = Math.ceil(sheetsContainer.getBoundingClientRect().height);
    applyDraftZoomBox(zoomBox, zoomSurface, geom.frameW, Math.max(unscaledH, paper.h + 2 * CANVAS_PAD), geom.scale);
  }

  renderBrackets();
  updateWordCountHud();
  if (hooks.onSheetsUpdated) hooks.onSheetsUpdated();

  if (pendingJumpToDiff) {
    pendingJumpToDiff = false;
    pendingScrollDocY = null;
    if (state.viewMode === "diff" && state.diffHunks.length > 0) {
      focusDiffHunk(0);
      if (hooks.onDiffFocusChanged) hooks.onDiffFocusChanged();
    }
  } else if (pendingScrollDocY !== null) {
    const restoreY = pendingScrollDocY;
    pendingScrollDocY = null;
    if (restoreY > 4) {
      scrollDocYIntoView(restoreY, "start", 24);
    }
  }
}

/**
 * Fast zoom-only path for Pages: On zoom changes and sidebar resizes (zero reflow, zero re-slicing).
 */
export function zoomOnlyDraft() {
  if (getLoadingDocId() !== null || !sourceEl) return;
  const frame = getDraftFrame();
  const docScroll = document.getElementById("__doc_scroll");
  const zoomBox = document.getElementById("__zoom_box");
  const zoomSurface = document.getElementById("__zoom_surface");
  if (!frame || !docScroll || !zoomBox || !zoomSurface) return;

  const hasBrackets = Boolean(sourceEl.querySelector("[data-word-max], [data-word-limit]"));
  const docStage = document.getElementById("__doc_stage");
  if (docStage) docStage.classList.toggle("has-brackets", hasBrackets);
  const geom = computeDraftGeometry(docScroll, hasBrackets);
  applyDraftFrameWidth(frame, zoomSurface, geom.frameW, geom.scale);
  applyDraftZoomBox(zoomBox, zoomSurface, geom.frameW, state.unscaledH, geom.scale);
  renderBrackets();
}

/**
 * Project section word-count brackets into #__bracket_layer alongside #__zoom_box.
 */
export function renderBrackets() {
  const layer = document.getElementById("__bracket_layer");
  const zoomBox = document.getElementById("__zoom_box");
  if (!layer || !zoomBox || !sourceEl) return;

  layer.innerHTML = "";
  const sections = getSectionWordCounts(sourceEl);
  if (sections.length === 0) return;

  const paper =
    (state.printConfig && state.printConfig.papers && state.printConfig.papers[state.printPrefs.paper]) ||
    { w: 816, h: 1056 };
  const marginPx = getCurrentMarginPx();
  const scale = state.effectiveScale || 1;
  const sourceTop = sourceEl.getBoundingClientRect().top;

  const rightEdgeX = state.pagesOn
    ? zoomBox.offsetLeft + (CANVAS_PAD + paper.w) * scale - 1
    : zoomBox.offsetLeft + zoomBox.offsetWidth - 1;

  for (let i = 0; i < sections.length; i++) {
    const sec = sections[i];
    if (!sec.max) continue;

    const countedChildren = Array.from(sec.el.children).filter((ch) => {
      if (sec.excludeSel) {
        try {
          if (ch.matches(sec.excludeSel)) return false;
        } catch {
          // Ignore invalid selector
        }
      }
      return true;
    });

    let startDocY;
    let endDocY;
    if (countedChildren.length > 0) {
      const firstR = countedChildren[0].getBoundingClientRect();
      const lastR = countedChildren[countedChildren.length - 1].getBoundingClientRect();
      startDocY = firstR.top - sourceTop;
      endDocY = lastR.bottom - sourceTop;
    } else {
      const r = sec.el.getBoundingClientRect();
      startDocY = r.top - sourceTop;
      endDocY = r.bottom - sourceTop;
    }

    const mappedStart = state.pagesOn
      ? mapDocYToSheetY(startDocY, state.slices, state.sheetTops, marginPx, "start")
      : startDocY;
    const mappedEnd = state.pagesOn
      ? mapDocYToSheetY(endDocY, state.slices, state.sheetTops, marginPx, "end")
      : endDocY;

    const topPx = zoomBox.offsetTop + mappedStart * scale;
    const heightPx = Math.max(24, (mappedEnd - mappedStart) * scale);

    const bracket = document.createElement("div");
    bracket.className = `__section_wc_bracket${sec.status === "over" ? " over" : ""}`;
    if (sec.el.id) bracket.dataset.sectionId = sec.el.id;
    bracket.dataset.limitLabel = sec.label;
    bracket.style.left = `${rightEdgeX}px`;
    bracket.style.top = `${topPx}px`;
    bracket.style.height = `${heightPx}px`;

    const badge = document.createElement("div");
    badge.className = `__section_wc_badge${sec.status === "over" ? " over" : ""}`;
    const limitDesc = sec.min > 0 ? `${sec.min}-${sec.max}` : `${sec.max}`;
    badge.setAttribute("data-dg-tooltip", `${sec.label}: ${sec.n} / ${limitDesc} words`);
    badge.innerHTML = `<span class="__wc_num">${sec.n}</span><span class="__wc_den">${sec.max}</span>`;

    bracket.appendChild(badge);
    layer.appendChild(bracket);
  }
}

/**
 * Update the bottom-right word count HUD (#__wc_hud).
 */
export function updateWordCountHud() {
  const hud = document.getElementById("__wc_hud");
  if (!hud) return;

  if (!sourceEl || !state.textIndex) {
    hud.textContent = "0 words";
    hud.classList.remove("has-selection");
    return;
  }

  const total = state.textIndex.wordTotal;
  const sections = getSectionWordCounts(sourceEl);

  if (selectionSnap && selectionSnap.words > 0) {
    hud.classList.add("has-selection");
    let htmlStr = `<strong>${selectionSnap.words}</strong> selected`;
    if (selectionSnap.sectionEl) {
      const sec = sections.find((s) => s.el === selectionSnap.sectionEl);
      if (sec && sec.max) {
        const cls = sec.status === "over" ? "wc-over" : sec.status === "under" ? "wc-under" : "wc-ok";
        htmlStr += ` &middot; <span class="${cls}">${sec.label}: ${sec.n} / ${sec.max}</span>`;
      }
    } else {
      htmlStr += ` / ${total} words`;
    }
    hud.innerHTML = htmlStr;
    return;
  }

  hud.classList.remove("has-selection");
  if (sections.length === 1 && sections[0].max) {
    const s = sections[0];
    const cls = s.status === "over" ? "wc-over" : s.status === "under" ? "wc-under" : "wc-ok";
    hud.innerHTML = `<span class="${cls}">${s.label}: ${s.n} / ${s.max} words</span>`;
    return;
  }
  hud.textContent = `${total} words`;
}

/**
 * Focus the idx-th diff hunk (including deletion-only hunks) and scroll into view.
 */
export function focusDiffHunk(idx) {
  const hunks = state.diffHunks || [];
  if (hunks.length === 0 || !sourceEl) return;
  const normIdx = ((idx % hunks.length) + hunks.length) % hunks.length;
  state.activeDiffIdx = normIdx;

  // Clear previous focus markers on source and sheet clones
  const doc = getDraftDoc();
  if (doc) {
    doc.querySelectorAll(".__diff_focus").forEach((el) => el.classList.remove("__diff_focus"));
  }

  const hunk = hunks[normIdx];
  hunk.el.classList.add("__diff_focus");
  if (hunk.pairedEl) hunk.pairedEl.classList.add("__diff_focus");

  // Mirror __diff_focus onto matching diff nodes inside every .ld-sheet-clone
  if (state.pagesOn && sheetClones.length > 0) {
    const srcNodes = Array.from(sourceEl.querySelectorAll("ins.__diff_add, del.__diff_del"));
    const primaryIdx = srcNodes.indexOf(hunk.el);
    const pairedIdx = hunk.pairedEl ? srcNodes.indexOf(hunk.pairedEl) : -1;
    for (let i = 0; i < sheetClones.length; i++) {
      const cloneNodes = sheetClones[i].querySelectorAll("ins.__diff_add, del.__diff_del");
      if (primaryIdx >= 0 && cloneNodes[primaryIdx]) cloneNodes[primaryIdx].classList.add("__diff_focus");
      if (pairedIdx >= 0 && cloneNodes[pairedIdx]) cloneNodes[pairedIdx].classList.add("__diff_focus");
    }
  }

  const docY = hunk.el.getBoundingClientRect().top - sourceEl.getBoundingClientRect().top;
  scrollDocYIntoView(docY, "start", 120);
}

/**
 * Single clean print path: transient unsandboxed hidden iframe loaded from /__doc?export=1.
 */
export function printCleanDraft() {
  const url = buildDocUrl({
    rev: state.loadedSnapshotId || "clean",
    view: "clean",
    exportMode: true,
    cacheBust: false,
  });

  const frame = document.createElement("iframe");
  frame.setAttribute("aria-hidden", "true");
  frame.style.position = "fixed";
  frame.style.top = "0";
  frame.style.left = "0";
  frame.style.width = "0";
  frame.style.height = "0";
  frame.style.border = "0";
  frame.style.opacity = "0";
  frame.style.pointerEvents = "none";

  let cleaned = false;
  const cleanup = () => {
    if (cleaned) return;
    cleaned = true;
    frame.remove();
  };

  frame.onload = async () => {
    const win = frame.contentWindow;
    const doc = frame.contentDocument;
    if (!win || !doc) {
      cleanup();
      return;
    }
    try {
      if (doc.fonts && doc.fonts.ready) {
        await Promise.race([doc.fonts.ready, sleep(1500)]);
      }
      win.addEventListener("afterprint", cleanup, { once: true });
      win.focus();
      win.print();
    } catch {
      cleanup();
    }
    setTimeout(cleanup, 60000);
  };

  document.body.appendChild(frame);
  frame.src = url;
}
