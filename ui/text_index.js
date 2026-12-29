/**
 * Canonical immutable logical TextIndex, word counts, section limits, anchor matching,
 * and selection-to-anchor mapping across both #__ld_source and cloned .ld-sheet-clone trees.
 */

const BLOCK_TAGS = new Set([
  "ADDRESS", "ARTICLE", "ASIDE", "BLOCKQUOTE", "BR", "DD", "DETAILS", "DIALOG",
  "DIV", "DL", "DT", "FIELDSET", "FIGCAPTION", "FIGURE", "FOOTER", "FORM",
  "H1", "H2", "H3", "H4", "H5", "H6", "HEADER", "HGROUP", "HR", "LI", "MAIN",
  "NAV", "OL", "P", "PRE", "SECTION", "TABLE", "TBODY", "TD", "TFOOT", "TH",
  "THEAD", "TR", "UL",
]);

const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);

export function normalizeQuoteChars(text) {
  return String(text || "")
    .replace(/[\u2018\u2019\u02BC]/g, "'")
    .replace(/[\u201C\u201D]/g, '"')
    .replace(/\u00A0/g, " ");
}

function normalizeChar(ch) {
  if (ch === "\u2018" || ch === "\u2019" || ch === "\u02BC") return "'";
  if (ch === "\u201C" || ch === "\u201D") return '"';
  if (ch === "\u00A0") return " ";
  return ch;
}

export function normalizeTextForMatch(text) {
  return normalizeQuoteChars(text).replace(/\s+/g, " ").trim();
}

export function countWords(text) {
  const trimmed = String(text || "").trim();
  if (!trimmed) return 0;
  const matches = trimmed.match(/\S+/g);
  return matches ? matches.length : 0;
}

/**
 * Collect all Text nodes under rootEl in deterministic TreeWalker document order.
 * Because .ld-sheet-clone is an exact cloneNode(true) of #__ld_source, the ordinal
 * of every Text node matches 1-to-1 across source and every sheet clone.
 */
export function collectTextNodes(rootEl) {
  const out = [];
  if (!rootEl || !rootEl.ownerDocument) return out;
  const tw = rootEl.ownerDocument.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = tw.nextNode())) {
    out.push(node);
  }
  return out;
}

function isElementExcluded(el, win, excludeSelector) {
  if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
  const tag = el.tagName;
  if (SKIP_TAGS.has(tag)) return true;
  if (tag === "DEL" && el.classList.contains("__diff_del")) return true;
  if (tag === "HR" && el.classList.contains("page-break")) return true;
  if (el.hidden) return true;
  if (excludeSelector && excludeSelector.trim()) {
    try {
      if (el.matches(excludeSelector)) return true;
    } catch {
      // Invalid user selector ignored cleanly
    }
  }
  if (win) {
    const cs = win.getComputedStyle(el);
    if (cs && cs.display === "none") return true;
  }
  return false;
}

/**
 * Build an immutable logical TextIndex over rootEl (#__ld_source).
 */
export function buildTextIndex(rootEl, excludeSelector = "") {
  const textNodes = collectTextNodes(rootEl);
  const nodeToOrd = new Map();
  for (let i = 0; i < textNodes.length; i++) {
    nodeToOrd.set(textNodes[i], i);
  }

  const chars = [];
  const map = []; // Each entry: { ord, offset, isSep }
  const win = rootEl && rootEl.ownerDocument ? rootEl.ownerDocument.defaultView : null;
  let pendingSpace = false;
  let lastOrd = 0;
  let lastOffset = 0;

  function walk(node) {
    if (!node) return;
    if (node.nodeType === Node.TEXT_NODE) {
      const ord = nodeToOrd.get(node);
      if (ord === undefined) return;
      const raw = node.nodeValue || "";
      for (let ci = 0; ci < raw.length; ci++) {
        const ch = normalizeChar(raw[ci]);
        if (/\s/.test(ch)) {
          if (chars.length > 0) pendingSpace = true;
        } else {
          if (pendingSpace) {
            chars.push(" ");
            map.push({ ord: lastOrd, offset: lastOffset, isSep: true });
            pendingSpace = false;
          }
          chars.push(ch);
          map.push({ ord, offset: ci, isSep: false });
          lastOrd = ord;
          lastOffset = ci + 1;
        }
      }
      return;
    }

    if (node.nodeType !== Node.ELEMENT_NODE) return;
    if (node !== rootEl && isElementExcluded(node, win, excludeSelector)) return;

    const isBlock = node !== rootEl && BLOCK_TAGS.has(node.tagName);
    if (isBlock && chars.length > 0) {
      pendingSpace = true;
    }
    for (let child = node.firstChild; child; child = child.nextSibling) {
      walk(child);
    }
    if (isBlock && chars.length > 0) {
      pendingSpace = true;
    }
  }

  if (rootEl) walk(rootEl);

  const normText = chars.join("");
  return Object.freeze({
    normText,
    lowerText: normText.toLowerCase(),
    map,
    textNodes,
    nodeToOrd,
    wordTotal: countWords(normText),
  });
}

export function wordCount(rootEl, excludeSelector = "") {
  if (!rootEl) return 0;
  return buildTextIndex(rootEl, excludeSelector).wordTotal;
}

/**
 * Inspect all sections carrying data-word-max / data-word-limit attributes.
 */
export function getSectionWordCounts(rootEl) {
  if (!rootEl) return [];
  const results = [];
  rootEl.querySelectorAll("[data-word-max], [data-word-limit]").forEach((el) => {
    const max = parseInt(el.dataset.wordMax || el.dataset.wordLimit || "0", 10);
    const min = parseInt(el.dataset.wordMin || "0", 10);
    const label = (el.dataset.limitLabel || "Section").trim();
    const excludeSel = (el.dataset.limitExclude || "").trim();
    const n = wordCount(el, excludeSel);
    let status = "ok";
    if (max > 0 && n > max) status = "over";
    else if (min > 0 && n < min) status = "under";
    results.push({ el, n, min, max, label, excludeSel, status });
  });
  return results;
}

/**
 * Resolve a comment anchor onto logical [start, end) offsets inside TextIndex.
 * Explicit `anchor` takes precedence over `quote`; falls back to case-insensitive match.
 */
export function resolveAnchor(index, quote, anchor, occurrence) {
  if (!index || !index.normText) return null;
  const primary = anchor && String(anchor).trim() ? String(anchor) : String(quote || "");
  const needle = normalizeTextForMatch(primary);
  if (!needle) return null;

  function findAll(haystack, target) {
    const hits = [];
    let pos = 0;
    while (pos <= haystack.length - target.length) {
      const idx = haystack.indexOf(target, pos);
      if (idx === -1) break;
      hits.push(idx);
      pos = idx + 1;
    }
    return hits;
  }

  let matches = findAll(index.normText, needle);
  if (matches.length === 0) {
    matches = findAll(index.lowerText, needle.toLowerCase());
  }
  if (matches.length === 0) return null;

  let picked = 0;
  if (Number.isInteger(occurrence) && occurrence >= 0 && occurrence < matches.length) {
    picked = occurrence;
  }
  const start = matches[picked];
  return {
    start,
    end: start + needle.length,
    occurrence: picked,
    totalMatches: matches.length,
  };
}

/**
 * Convert logical [start, end) offsets to a live DOM Range on targetTextNodes
 * (either #__ld_source's textNodes or any .ld-sheet-clone's textNodes).
 */
export function logicalRangeToDomRange(doc, targetTextNodes, index, start, end) {
  if (!doc || !targetTextNodes || !index || !index.map.length) return null;
  if (start < 0 || end <= start || start >= index.map.length) return null;
  const clampedEnd = Math.min(end, index.map.length);

  let sIdx = start;
  while (sIdx < clampedEnd && index.map[sIdx].isSep) sIdx += 1;
  let eIdx = clampedEnd - 1;
  while (eIdx >= sIdx && index.map[eIdx].isSep) eIdx -= 1;
  if (sIdx > eIdx) return null;

  const sEntry = index.map[sIdx];
  const eEntry = index.map[eIdx];
  const startNode = targetTextNodes[sEntry.ord];
  const endNode = targetTextNodes[eEntry.ord];
  if (!startNode || !endNode) return null;

  const startOffset = Math.max(0, Math.min(sEntry.offset, startNode.length));
  const endOffset = Math.max(0, Math.min(eEntry.offset + 1, endNode.length));
  try {
    const range = doc.createRange();
    range.setStart(startNode, startOffset);
    range.setEnd(endNode, endOffset);
    return range;
  } catch {
    return null;
  }
}

/**
 * Resolve a DOM boundary (container, offset) inside rootEl to the nearest logical offset in index.
 */
function domPointToLogical(rootEl, textNodes, index, container, offset, preferEnd) {
  if (!rootEl || !index || !index.map.length) return -1;
  const nodeToOrd = new Map();
  for (let i = 0; i < textNodes.length; i++) {
    nodeToOrd.set(textNodes[i], i);
  }

  let targetOrd = -1;
  let targetOff = 0;

  if (container.nodeType === Node.TEXT_NODE) {
    const ord = nodeToOrd.get(container);
    if (ord === undefined) return -1;
    targetOrd = ord;
    targetOff = offset;
  } else if (container.nodeType === Node.ELEMENT_NODE) {
    const children = container.childNodes;
    const probe = offset < children.length ? children[offset] : container;
    for (let i = 0; i < textNodes.length; i++) {
      const tn = textNodes[i];
      if (!preferEnd) {
        const cmp = probe.compareDocumentPosition(tn);
        if (tn === probe || (cmp & Node.DOCUMENT_POSITION_CONTAINED_BY) || (cmp & Node.DOCUMENT_POSITION_FOLLOWING)) {
          targetOrd = i;
          targetOff = 0;
          break;
        }
      } else {
        const cmp = probe.compareDocumentPosition(tn);
        if (tn === probe || (cmp & Node.DOCUMENT_POSITION_PRECEDING)) {
          targetOrd = i;
          targetOff = tn.length;
        }
      }
    }
    if (targetOrd === -1) return -1;
  } else {
    return -1;
  }

  if (!preferEnd) {
    for (let k = 0; k < index.map.length; k++) {
      const m = index.map[k];
      if (m.isSep) continue;
      if (m.ord > targetOrd || (m.ord === targetOrd && m.offset >= targetOff)) {
        return k;
      }
    }
    return index.map.length;
  }

  let lastMatch = -1;
  for (let k = 0; k < index.map.length; k++) {
    const m = index.map[k];
    if (m.isSep) continue;
    if (m.ord < targetOrd || (m.ord === targetOrd && m.offset < targetOff)) {
      lastMatch = k + 1;
    } else if (m.ord > targetOrd) {
      break;
    }
  }
  return lastMatch;
}

/**
 * Map the current selection inside draftDoc back to canonical logical offsets,
 * quote text, occurrence index, contextual section info, and local bounding rect.
 * Handles multi-range Firefox selections and clips Pages: On sheet-clone selections
 * to each sheet's visible viewport slice.
 */
export function selectionToAnchor(draftDoc, sourceEl, index, pagesOn) {
  if (!draftDoc || !sourceEl || !index || !index.normText) return null;
  const sel = draftDoc.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return null;

  let minStart = Infinity;
  let maxEnd = -1;
  let unionRect = null;

  for (let r = 0; r < sel.rangeCount; r++) {
    const range = sel.getRangeAt(r);
    if (!range || range.collapsed) continue;

    let root = null;
    let textNodes = null;
    let clipRect = null;

    if (pagesOn) {
      const startEl = range.startContainer.nodeType === Node.ELEMENT_NODE
        ? range.startContainer
        : range.startContainer.parentElement;
      const cloneEl = startEl ? startEl.closest(".ld-sheet-clone") : null;
      if (!cloneEl) continue;
      root = cloneEl;
      textNodes = collectTextNodes(cloneEl);
      const vp = cloneEl.closest(".ld-sheet-viewport");
      clipRect = vp ? vp.getBoundingClientRect() : null;
    } else {
      if (!sourceEl.contains(range.startContainer) && !sourceEl.contains(range.endContainer)) {
        continue;
      }
      root = sourceEl;
      textNodes = index.textNodes;
    }

    let s = domPointToLogical(root, textNodes, index, range.startContainer, range.startOffset, false);
    let e = domPointToLogical(root, textNodes, index, range.endContainer, range.endOffset, true);
    if (s < 0 || e <= s) continue;

    // In Pages: On, clip any hidden off-viewport characters at the edges of a sheet clone.
    if (pagesOn && clipRect) {
      const visibleCheck = (logicalIdx) => {
        const entry = index.map[logicalIdx];
        if (!entry || entry.isSep) return true;
        const tn = textNodes[entry.ord];
        if (!tn || entry.offset >= tn.length) return false;
        const probe = draftDoc.createRange();
        probe.setStart(tn, entry.offset);
        probe.setEnd(tn, Math.min(tn.length, entry.offset + 1));
        const pr = probe.getBoundingClientRect();
        if (pr.width === 0 && pr.height === 0) return false;
        const midY = (pr.top + pr.bottom) / 2;
        return midY >= clipRect.top - 1 && midY <= clipRect.bottom + 1;
      };
      while (s < e && !visibleCheck(s)) s += 1;
      while (e > s && !visibleCheck(e - 1)) e -= 1;
      if (e <= s) continue;
    }

    if (s < minStart) minStart = s;
    if (e > maxEnd) maxEnd = e;

    const rects = range.getClientRects();
    for (let k = 0; k < rects.length; k++) {
      const rc = rects[k];
      if (rc.width <= 0 && rc.height <= 0) continue;
      if (clipRect) {
        const midY = (rc.top + rc.bottom) / 2;
        if (midY < clipRect.top - 1 || midY > clipRect.bottom + 1) continue;
      }
      if (!unionRect) {
        unionRect = { left: rc.left, top: rc.top, right: rc.right, bottom: rc.bottom };
      } else {
        unionRect.left = Math.min(unionRect.left, rc.left);
        unionRect.top = Math.min(unionRect.top, rc.top);
        unionRect.right = Math.max(unionRect.right, rc.right);
        unionRect.bottom = Math.max(unionRect.bottom, rc.bottom);
      }
    }
  }

  if (minStart >= maxEnd || !Number.isFinite(minStart)) return null;

  // Trim boundary spaces from logical range
  while (minStart < maxEnd && index.normText[minStart] === " ") minStart += 1;
  while (maxEnd > minStart && index.normText[maxEnd - 1] === " ") maxEnd -= 1;
  if (maxEnd <= minStart) return null;

  const quote = index.normText.slice(minStart, maxEnd).trim();
  if (!quote) return null;

  // Count exact prior occurrences of quote in normText
  let occurrence = 0;
  let searchPos = 0;
  while (searchPos < minStart) {
    const hit = index.normText.indexOf(quote, searchPos);
    if (hit === -1 || hit >= minStart) break;
    occurrence += 1;
    searchPos = hit + 1;
  }

  // Locate enclosing word-limited section on canonical #__ld_source
  let sectionEl = null;
  const startEntry = index.map[minStart];
  if (startEntry && index.textNodes[startEntry.ord]) {
    const parentEl = index.textNodes[startEntry.ord].parentElement;
    if (parentEl) {
      sectionEl = parentEl.closest("[data-word-max], [data-word-limit]");
    }
  }

  const boundingRectLocal = unionRect
    ? {
        left: unionRect.left,
        top: unionRect.top,
        right: unionRect.right,
        bottom: unionRect.bottom,
        width: unionRect.right - unionRect.left,
        height: unionRect.bottom - unionRect.top,
      }
    : null;

  return {
    quote,
    occurrence,
    words: countWords(quote),
    start: minStart,
    end: maxEnd,
    sectionEl,
    boundingRectLocal,
  };
}
