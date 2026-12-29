/**
 * Sole zoom owner for both the draft workspace (#__doc_scroll -> #__zoom_box -> #__zoom_surface -> #__draft_frame)
 * and HTML material iframes.
 */

import { DIRTY, clampZoom, saveGlobalPrefs, scheduleRender, setState, state } from "./store.js";

export const CANVAS_PAD = 16;
export const BRACKET_RAIL_W = 48;

let draftResizeObserver = null;
let lastObservedClientW = 0;

/**
 * Compute logical iframe width and presentation scale from #__doc_scroll.clientWidth.
 */
export function computeDraftGeometry(scrollEl, hasBrackets = false) {
  const clientW = scrollEl ? scrollEl.clientWidth : 900;
  let padX = 32;
  if (scrollEl) {
    const cs = getComputedStyle(scrollEl);
    padX = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0);
  }
  const availW = Math.max(240, clientW - padX);

  if (state.pagesOn) {
    const paper =
      (state.printConfig && state.printConfig.papers && state.printConfig.papers[state.printPrefs.paper]) ||
      { w: 816, h: 1056 };
    const frameW = paper.w + 2 * CANVAS_PAD;
    const railW = hasBrackets ? BRACKET_RAIL_W : 0;
    const fitScale = Math.min(1, Math.max(0.25, (availW - railW) / frameW));
    const scale = fitScale * (state.draftZoom / 100);
    return { scale, frameW, fitScale, canvasPad: CANVAS_PAD };
  }

  const scale = state.draftZoom / 100;
  const railW = hasBrackets ? BRACKET_RAIL_W : 0;
  const maxLogicalW = Math.floor((availW - railW) / scale);
  const frameW = Math.max(320, Math.min(820, maxLogicalW));
  return { scale, frameW, fitScale: 1.0, canvasPad: 0 };
}

/**
 * Apply logical unscaled width to #__zoom_surface and update --ld-scale inside #__draft_frame
 * so Pages: Off horizontal padding stays visually constant across zoom levels.
 */
export function applyDraftFrameWidth(draftFrame, zoomSurface, frameW, scale) {
  if (zoomSurface) {
    zoomSurface.style.width = `${frameW}px`;
  }
  if (draftFrame && draftFrame.contentDocument && draftFrame.contentDocument.documentElement) {
    draftFrame.contentDocument.documentElement.style.setProperty("--ld-scale", String(scale));
  }
}

/**
 * Apply final scaled dimensions to #__zoom_box (overflow: hidden) and transform to #__zoom_surface.
 */
export function applyDraftZoomBox(zoomBox, zoomSurface, frameW, unscaledH, scale) {
  const safeH = Math.max(120, Math.ceil(Number(unscaledH) || 120));
  state.unscaledW = frameW;
  state.unscaledH = safeH;
  state.effectiveScale = scale;

  if (zoomSurface) {
    zoomSurface.style.width = `${frameW}px`;
    zoomSurface.style.height = `${safeH}px`;
    zoomSurface.style.transform = Math.abs(scale - 1) < 0.0005 ? "none" : `scale(${scale})`;
  }
  if (zoomBox) {
    zoomBox.style.width = `${Math.ceil(frameW * scale)}px`;
    zoomBox.style.height = `${Math.ceil(safeH * scale)}px`;
  }
}

/**
 * Apply independent zoom to an HTML material iframe (owned exclusively by zoom.js).
 */
export function applyMaterialZoom(iframeEl, zoomPct) {
  if (!iframeEl || !iframeEl.contentDocument) return;
  const doc = iframeEl.contentDocument;
  const root = doc.documentElement;
  const body = doc.body;
  if (!root || !body) return;
  const pct = clampZoom(zoomPct);
  const scale = pct / 100;

  if (typeof CSS !== "undefined" && typeof CSS.supports === "function" && CSS.supports("zoom", "1.1")) {
    root.style.zoom = Math.abs(scale - 1) < 0.0005 ? "" : String(scale);
    body.style.transform = "";
    body.style.transformOrigin = "";
    body.style.width = "";
  } else {
    root.style.zoom = "";
    if (Math.abs(scale - 1) < 0.0005) {
      body.style.transform = "";
      body.style.transformOrigin = "";
      body.style.width = "";
    } else {
      body.style.transformOrigin = "top left";
      body.style.transform = `scale(${scale})`;
      body.style.width = `${100 / scale}%`;
    }
  }
}

/**
 * Convert an iframe-local client rect (relative to draftFrame's inner viewport) into
 * either top-level viewport coordinates (when containerEl is null) or containerEl's
 * scroll-adjusted local coordinate space.
 */
export function rectToWorkspace(draftFrame, rectLocal, containerEl = null) {
  if (!draftFrame || !rectLocal) return null;
  const fRect = draftFrame.getBoundingClientRect();
  const s = state.effectiveScale || 1;
  const vpLeft = fRect.left + rectLocal.left * s;
  const vpTop = fRect.top + rectLocal.top * s;
  const vpWidth = rectLocal.width * s;
  const vpHeight = rectLocal.height * s;

  if (!containerEl) {
    return {
      left: vpLeft,
      top: vpTop,
      right: vpLeft + vpWidth,
      bottom: vpTop + vpHeight,
      width: vpWidth,
      height: vpHeight,
    };
  }
  const cRect = containerEl.getBoundingClientRect();
  const left = vpLeft - cRect.left + (containerEl.scrollLeft || 0);
  const top = vpTop - cRect.top + (containerEl.scrollTop || 0);
  return {
    left,
    top,
    right: left + vpWidth,
    bottom: top + vpHeight,
    width: vpWidth,
    height: vpHeight,
  };
}

/**
 * Observe #__doc_scroll.clientWidth strictly (scrollbar-gutter: stable prevents oscillation).
 */
export function initDraftResizeObserver(scrollEl) {
  if (!scrollEl || typeof ResizeObserver === "undefined") return;
  if (draftResizeObserver) {
    draftResizeObserver.disconnect();
  }
  lastObservedClientW = Math.round(scrollEl.clientWidth);
  draftResizeObserver = new ResizeObserver(() => {
    const nextW = Math.round(scrollEl.clientWidth);
    if (nextW <= 0 || nextW === lastObservedClientW) return;
    lastObservedClientW = nextW;
    if (state.activeTab !== "work") return;
    scheduleRender(state.pagesOn ? DIRTY.ZOOM_ONLY : DIRTY.LAYOUT);
  });
  draftResizeObserver.observe(scrollEl);
}

export function setDraftZoom(nextZoom) {
  const z = clampZoom(nextZoom);
  if (z === state.draftZoom) return;
  setState({ draftZoom: z }, DIRTY.CHROME | (state.pagesOn ? DIRTY.ZOOM_ONLY : DIRTY.LAYOUT));
  saveGlobalPrefs();
}

export function setMaterialZoom(nextZoom) {
  const z = clampZoom(nextZoom);
  if (z === state.materialZoom) return;
  setState({ materialZoom: z }, DIRTY.CHROME | DIRTY.MATERIALS);
  saveGlobalPrefs();
}

export function stepActiveZoom(delta) {
  if (state.activeTab === "work") {
    setDraftZoom(state.draftZoom + delta);
  } else {
    setMaterialZoom(state.materialZoom + delta);
  }
}

export function resetActiveZoom() {
  if (state.activeTab === "work") {
    setDraftZoom(100);
  } else {
    setMaterialZoom(100);
  }
}
