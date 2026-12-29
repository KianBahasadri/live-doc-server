/**
 * Pure pagination slicer and Y-coordinate mappers.
 * Zero DOM access; safe to call directly from unit and fuzz tests.
 */

export const EPS = 0.5;

/**
 * Compute non-overlapping page slices from sorted visual atoms.
 *
 * Every returned slice satisfies:
 *   EPS < (slice.endY - slice.startY) <= cap + EPS
 * Empty documents (totalContentH <= EPS) or documents with zero content atoms return [].
 */
export function computePageSlices(atoms, pageContentH, totalContentH) {
  const cap = Math.max(200, Number(pageContentH) || 864);
  const docH = Math.max(0, Number(totalContentH) || 0);
  if (docH <= EPS) return [];

  const rawAtoms = Array.isArray(atoms) ? atoms : [];
  const list = [];
  let hasAnyContent = false;

  for (let idx = 0; idx < rawAtoms.length; idx++) {
    const a = rawAtoms[idx];
    if (!a || typeof a !== "object") continue;
    if (a.forcedBreak) {
      const t = Math.max(0, Math.min(docH, Number(a.top) || 0));
      list.push({
        top: t,
        bottom: t,
        forcedBreak: true,
        keepWithNext: false,
        hasContent: false,
        groupId: null,
        groupLen: 0,
        lineIndex: 0,
      });
      continue;
    }
    const top = Math.max(0, Math.min(docH, Number(a.top) || 0));
    const bottom = Math.max(top, Math.min(docH, Number(a.bottom) || 0));
    if (bottom - top <= 0.05) continue;
    const hasContent = a.hasContent !== false;
    if (hasContent) hasAnyContent = true;
    list.push({
      top,
      bottom,
      forcedBreak: false,
      keepWithNext: Boolean(a.keepWithNext),
      hasContent,
      groupId: a.groupId ?? null,
      groupLen: Number(a.groupLen) || 0,
      lineIndex: Number(a.lineIndex) || 0,
    });
  }

  // If the caller supplied explicit atoms and none contain content, emit zero blank pages.
  if (rawAtoms.length > 0 && !hasAnyContent) return [];

  // Fallback when no atoms were supplied for a non-empty document height.
  if (rawAtoms.length === 0) {
    const fallback = [];
    let cur = 0;
    while (docH - cur > cap + EPS) {
      fallback.push({ startY: cur, endY: cur + cap });
      cur += cap;
    }
    if (docH - cur > EPS) {
      fallback.push({ startY: cur, endY: docH });
    }
    return fallback;
  }

  list.sort((a, b) => {
    if (a.top !== b.top) return a.top - b.top;
    if (a.forcedBreak !== b.forcedBreak) return a.forcedBreak ? -1 : 1;
    return a.bottom - b.bottom;
  });

  const slices = [];

  function pushSlice(startY, endY) {
    let s = Math.max(0, startY);
    let e = Math.min(docH, endY);
    if (slices.length > 0 && s < slices[slices.length - 1].endY) {
      s = slices[slices.length - 1].endY;
    }
    if (e - s > cap + EPS) {
      e = s + cap;
    }
    if (e - s > EPS) {
      slices.push({ startY: s, endY: e });
    }
  }

  function maxBottom(items, count) {
    let m = 0;
    for (let k = 0; k < count; k++) {
      if (items[k].bottom > m) m = items[k].bottom;
    }
    return m;
  }

  let pageTop = null;
  let pageAtoms = [];
  let i = 0;

  while (i < list.length) {
    const atom = list[i];

    // Forced page break: close non-empty page, never emit blank pages.
    if (atom.forcedBreak) {
      if (pageAtoms.length > 0) {
        const endY = Math.min(pageTop + cap + EPS, maxBottom(pageAtoms, pageAtoms.length));
        pushSlice(pageTop, endY);
        pageTop = null;
        pageAtoms = [];
      }
      i += 1;
      continue;
    }

    // Ignore layout-only empty spacers.
    if (!atom.hasContent) {
      i += 1;
      continue;
    }

    const atomH = atom.bottom - atom.top;

    // Oversized atomic block taller than one page content area.
    if (atomH > cap + EPS) {
      if (pageAtoms.length > 0) {
        const endY = Math.min(pageTop + cap + EPS, maxBottom(pageAtoms, pageAtoms.length));
        pushSlice(pageTop, endY);
        pageTop = null;
        pageAtoms = [];
        continue;
      }
      const prevEnd = slices.length > 0 ? slices[slices.length - 1].endY : 0;
      let cur = Math.max(prevEnd, atom.top);
      while (atom.bottom - cur > cap + EPS) {
        pushSlice(cur, cur + cap);
        cur += cap;
      }
      if (atom.bottom - cur > EPS) {
        pageTop = cur;
        pageAtoms = [{ ...atom, top: cur, bottom: atom.bottom }];
      } else {
        pageTop = null;
        pageAtoms = [];
      }
      i += 1;
      continue;
    }

    // Open a new page if none is active.
    if (pageTop === null) {
      if (slices.length === 0) {
        // Keep small leading top margin on page 1 when atom still fits from 0.
        pageTop = atom.bottom <= cap + EPS ? 0 : atom.top;
      } else {
        // Discard empty inter-atom whitespace between consecutive pages.
        const prevEnd = slices[slices.length - 1].endY;
        pageTop = Math.max(prevEnd, atom.top);
      }
      pageAtoms = [atom];
      i += 1;
      continue;
    }

    // Fits on the current page.
    if (atom.bottom - pageTop <= cap + EPS) {
      pageAtoms.push(atom);
      i += 1;
      continue;
    }

    // Does not fit on the current page: apply widow/orphan and keepWithNext rules.
    let pullCount = 0;

    if (atom.groupId != null && atom.groupLen >= 4 && pageAtoms.length > 1) {
      let tailInGroup = 0;
      for (let k = pageAtoms.length - 1; k >= 0; k--) {
        if (pageAtoms[k].groupId === atom.groupId) tailInGroup += 1;
        else break;
      }
      const isOrphan = tailInGroup === 1;
      const isWidow = atom.lineIndex === atom.groupLen - 1 && tailInGroup >= 3;
      if (isOrphan || isWidow) {
        const pulledTop = pageAtoms[pageAtoms.length - 1].top;
        if (atom.bottom - pulledTop <= cap + EPS) {
          pullCount = 1;
        }
      }
    }

    const keptAfterWidow = pageAtoms.length - pullCount;
    let headingChain = 0;
    while (
      headingChain < 3 &&
      keptAfterWidow - headingChain - 1 >= 1 &&
      pageAtoms[keptAfterWidow - headingChain - 1].keepWithNext
    ) {
      headingChain += 1;
    }
    if (headingChain > 0) {
      const firstMoved = pageAtoms[keptAfterWidow - headingChain];
      if (atom.bottom - firstMoved.top <= cap + EPS) {
        pullCount += headingChain;
      }
    }

    const keptCount = Math.max(1, pageAtoms.length - pullCount);
    const actualPull = pageAtoms.length - keptCount;
    const endY = Math.min(pageTop + cap + EPS, maxBottom(pageAtoms, keptCount));
    pushSlice(pageTop, endY);

    // Rewind index by pulled atoms; since keptCount >= 1, progress is strictly guaranteed.
    i -= actualPull;
    pageTop = null;
    pageAtoms = [];
  }

  if (pageAtoms.length > 0) {
    const endY = Math.min(pageTop + cap + EPS, maxBottom(pageAtoms, pageAtoms.length));
    pushSlice(pageTop, endY);
  }

  return slices;
}

/**
 * Map a canonical #__ld_source Y coordinate to displayed Y inside the sheets canvas.
 *
 * Uses half-open slice intervals [startY, endY) with explicit affinity:
 *   - "start": boundary docY === s.endY maps to the next slice start (jump target / element top).
 *   - "end":   boundary docY === s.endY stays at the current slice end (bracket / element bottom).
 */
export function mapDocYToSheetY(docY, slices, sheetTops, padTop, affinity = "start") {
  const y = Number(docY) || 0;
  if (!Array.isArray(slices) || slices.length === 0) return y;
  const pad = Number(padTop) || 0;
  const tops = Array.isArray(sheetTops) ? sheetTops : [];

  if (y <= slices[0].startY) {
    return (tops[0] || 0) + pad;
  }

  for (let k = 0; k < slices.length; k++) {
    const s = slices[k];
    const base = (tops[k] || 0) + pad;

    if (affinity === "end") {
      if (y > s.startY && y <= s.endY) {
        return base + (y - s.startY);
      }
    } else {
      if (y >= s.startY && y < s.endY) {
        return base + (y - s.startY);
      }
    }

    if (k + 1 < slices.length) {
      const next = slices[k + 1];
      if (y >= s.endY && y <= next.startY) {
        if (affinity === "end") {
          return base + (s.endY - s.startY);
        }
        return (tops[k + 1] || 0) + pad;
      }
    }
  }

  const lastIdx = slices.length - 1;
  const last = slices[lastIdx];
  return (tops[lastIdx] || 0) + pad + (last.endY - last.startY);
}

/**
 * Inverse mapping from displayed sheet canvas Y back to canonical #__ld_source Y.
 */
export function sheetYToDocY(sheetY, slices, sheetTops, padTop) {
  const y = Number(sheetY) || 0;
  if (!Array.isArray(slices) || slices.length === 0) return y;
  const pad = Number(padTop) || 0;
  const tops = Array.isArray(sheetTops) ? sheetTops : [];

  const firstTop = (tops[0] || 0) + pad;
  if (y <= firstTop) return slices[0].startY;

  for (let k = 0; k < slices.length; k++) {
    const s = slices[k];
    const top = (tops[k] || 0) + pad;
    const h = s.endY - s.startY;
    const bot = top + h;
    if (y >= top && y <= bot) {
      return s.startY + (y - top);
    }
    if (k + 1 < slices.length) {
      const nextTop = (tops[k + 1] || 0) + pad;
      if (y > bot && y < nextTop) {
        return y < (bot + nextTop) / 2 ? s.endY : slices[k + 1].startY;
      }
    }
  }

  return slices[slices.length - 1].endY;
}
