/**
 * Material tabs, HTML/PDF viewer iframes, independent material zoom (via zoom.js),
 * and simple one-way double-column spread view (left owns scrollbar, right tracks offset).
 */

import { DIRTY, saveProjectSession, scheduleRender, setState, state } from "./store.js";
import { applyMaterialZoom } from "./zoom.js";

const leftFrames = new Map(); // materialId -> iframe
const rightFrames = new Map(); // materialId -> companion right-column iframe
const hooks = {
  onShortcutKey: null,
};

export function registerMaterialHooks(nextHooks) {
  Object.assign(hooks, nextHooks || {});
}

export function clearMaterialFrames() {
  leftFrames.forEach((f) => f.remove());
  leftFrames.clear();
  rightFrames.forEach((f) => f.remove());
  rightFrames.clear();
}

export function getAllFileTabIds() {
  return ["work", ...(state.materials || []).map((m) => m.id)];
}

export function stepFileTab(delta) {
  const ids = getAllFileTabIds();
  if (ids.length <= 1) return false;
  const curIdx = Math.max(0, ids.indexOf(state.activeTab));
  const nextIdx = (curIdx + delta + ids.length) % ids.length;
  switchTab(ids[nextIdx]);
  return true;
}

export function selectFileTabByIndex(zeroIdx) {
  const ids = getAllFileTabIds();
  if (zeroIdx < 0 || zeroIdx >= ids.length) return false;
  switchTab(ids[zeroIdx]);
  return true;
}

export function getActiveMaterial() {
  if (state.activeTab === "work") return null;
  return state.materials.find((m) => m.id === state.activeTab) || null;
}

export function getActiveMaterialKind() {
  const mat = getActiveMaterial();
  return mat ? mat.kind : null;
}

export function switchTab(tabId) {
  const valid = tabId === "work" || state.materials.some((m) => m.id === tabId);
  const nextTab = valid ? tabId : "work";
  const url = new URL(window.location.href);
  if (nextTab === "work") {
    url.searchParams.delete("tab");
  } else {
    url.searchParams.set("tab", nextTab);
  }
  history.replaceState(null, "", url.toString());

  setState({ activeTab: nextTab }, DIRTY.CHROME | DIRTY.MATERIALS | (nextTab === "work" ? DIRTY.LAYOUT : 0));
  saveProjectSession();
}

export function toggleSpreadMode() {
  const mat = getActiveMaterial();
  if (!mat || mat.kind === "pdf") return;
  setState({ spreadMode: !state.spreadMode }, DIRTY.CHROME | DIRTY.MATERIALS);
  saveProjectSession();
}

function syncRightColumnScroll(leftFrame, rightFrame) {
  if (!leftFrame || !rightFrame) return;
  const lWin = leftFrame.contentWindow;
  const rWin = rightFrame.contentWindow;
  const rDoc = rightFrame.contentDocument;
  if (!lWin || !rWin || !rDoc || !rDoc.documentElement) return;
  const step = Math.max(100, lWin.innerHeight - 24);
  const maxRight = Math.max(0, rDoc.documentElement.scrollHeight - rWin.innerHeight);
  const targetY = Math.min(maxRight, Math.max(0, lWin.scrollY + step));
  rWin.scrollTo(0, targetY);
}

function lockRightFrameOverflow(rightFrame) {
  if (!rightFrame || !rightFrame.contentDocument) return;
  const doc = rightFrame.contentDocument;
  if (doc.documentElement) doc.documentElement.style.overflow = "hidden";
  if (doc.body) doc.body.style.overflow = "hidden";
}

function ensureLeftFrame(mat) {
  const viewer = document.getElementById("__material_viewer");
  if (!viewer) return null;
  let frame = leftFrames.get(mat.id);
  const targetSrc = mat.kind === "pdf"
    ? `${state.apiBase}/__pdf_viewer?src=${encodeURIComponent(mat.url)}`
    : mat.url;

  if (!frame) {
    frame = document.createElement("iframe");
    frame.className = `__mat_frame${mat.kind === "pdf" ? " __pdf_viewer_frame" : ""}`;
    frame.dataset.tab = mat.id;
    frame.title = mat.title;
    if (mat.kind !== "pdf") {
      frame.setAttribute("sandbox", "allow-same-origin");
    }
    frame.addEventListener("load", () => {
      if (mat.kind === "pdf") {
        notifyPdfFrameTheme(frame);
      } else {
        if (frame.contentDocument && frame.contentDocument.documentElement) {
          frame.contentDocument.documentElement.dataset.theme = state.resolvedTheme;
        }
        applyMaterialZoom(frame, state.materialZoom);
        const lWin = frame.contentWindow;
        if (lWin) {
          lWin.addEventListener(
            "keydown",
            (e) => {
              if (hooks.onShortcutKey) hooks.onShortcutKey(e);
            },
            true
          );
          lWin.addEventListener("scroll", () => {
            if (!state.spreadMode || state.activeTab !== mat.id) return;
            const rFrame = rightFrames.get(mat.id);
            if (rFrame) syncRightColumnScroll(frame, rFrame);
          }, { passive: true });
          lWin.addEventListener("resize", () => {
            if (!state.spreadMode || state.activeTab !== mat.id) return;
            const rFrame = rightFrames.get(mat.id);
            if (rFrame) syncRightColumnScroll(frame, rFrame);
          });
        }
        if (state.spreadMode && state.activeTab === mat.id) {
          const rFrame = rightFrames.get(mat.id);
          if (rFrame) syncRightColumnScroll(frame, rFrame);
        }
      }
    });
    frame.src = targetSrc;
    viewer.appendChild(frame);
    leftFrames.set(mat.id, frame);
  }
  return frame;
}

function ensureRightFrame(mat, leftFrame) {
  const viewer = document.getElementById("__material_viewer");
  if (!viewer || mat.kind === "pdf") return null;
  let rFrame = rightFrames.get(mat.id);
  if (!rFrame) {
    rFrame = document.createElement("iframe");
    rFrame.className = "__mat_frame_right";
    rFrame.dataset.tab = mat.id;
    rFrame.title = `${mat.title} (Next page)`;
    rFrame.setAttribute("sandbox", "allow-same-origin");
    rFrame.setAttribute("scrolling", "no");
    rFrame.addEventListener("load", () => {
      if (rFrame.contentDocument && rFrame.contentDocument.documentElement) {
        rFrame.contentDocument.documentElement.dataset.theme = state.resolvedTheme;
      }
      lockRightFrameOverflow(rFrame);
      applyMaterialZoom(rFrame, state.materialZoom);
      syncRightColumnScroll(leftFrame, rFrame);
      if (rFrame.contentWindow) {
        rFrame.contentWindow.addEventListener(
          "keydown",
          (e) => {
            if (hooks.onShortcutKey) hooks.onShortcutKey(e);
          },
          true
        );
      }
    });
    rFrame.src = mat.url;
    viewer.appendChild(rFrame);
    rightFrames.set(mat.id, rFrame);
  }
  return rFrame;
}

function notifyPdfFrameTheme(frame) {
  if (!frame || !frame.contentWindow) return;
  try {
    frame.contentWindow.postMessage(
      { type: "live-doc-theme", mode: state.themeMode, resolved: state.resolvedTheme },
      window.location.origin
    );
  } catch {
    // Ignore cross-window errors before frame finishes booting
  }
}

export function syncMaterialThemes() {
  leftFrames.forEach((frame, tid) => {
    const mat = state.materials.find((m) => m.id === tid);
    if (mat && mat.kind === "pdf") {
      notifyPdfFrameTheme(frame);
    } else if (frame.contentDocument && frame.contentDocument.documentElement) {
      frame.contentDocument.documentElement.dataset.theme = state.resolvedTheme;
    }
  });
  rightFrames.forEach((frame) => {
    if (frame.contentDocument && frame.contentDocument.documentElement) {
      frame.contentDocument.documentElement.dataset.theme = state.resolvedTheme;
    }
  });
}

export function applyActiveMaterialZoom() {
  const mat = getActiveMaterial();
  if (!mat || mat.kind === "pdf") return;
  const lFrame = leftFrames.get(mat.id);
  if (lFrame) applyMaterialZoom(lFrame, state.materialZoom);
  const rFrame = rightFrames.get(mat.id);
  if (rFrame) {
    applyMaterialZoom(rFrame, state.materialZoom);
    if (state.spreadMode && lFrame) {
      syncRightColumnScroll(lFrame, rFrame);
    }
  }
}

export function renderMaterialTabs() {
  const tablist = document.getElementById("__top_tablist");
  if (!tablist) return;

  tablist.innerHTML = "";

  const items = [{ id: "work", title: "My Work" }].concat(
    (state.materials || []).map((m) => ({ id: m.id, title: m.title }))
  );

  const buttons = [];
  for (let i = 0; i < items.length; i++) {
    const item = items[i];
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `top-tab${state.activeTab === item.id ? " active" : ""}`;
    btn.setAttribute("role", "tab");
    btn.setAttribute("aria-selected", state.activeTab === item.id ? "true" : "false");
    btn.tabIndex = state.activeTab === item.id ? 0 : -1;
    btn.dataset.tab = item.id;
    btn.textContent = item.title;
    btn.addEventListener("click", () => switchTab(item.id));
    tablist.appendChild(btn);
    buttons.push(btn);
  }

  buttons.forEach((btn, idx) => {
    btn.addEventListener("keydown", (e) => {
      let nextIdx = -1;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % buttons.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + buttons.length) % buttons.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = buttons.length - 1;
      if (nextIdx >= 0) {
        e.preventDefault();
        buttons[nextIdx].focus();
        buttons[nextIdx].click();
      }
    });
  });
}

export function renderMaterials() {
  const viewer = document.getElementById("__material_viewer");
  const mat = getActiveMaterial();
  const isMaterial = Boolean(mat);
  const isPdf = Boolean(mat && mat.kind === "pdf");
  const twoColActive = Boolean(mat && !isPdf && state.spreadMode);

  document.body.classList.toggle("__viewing_material", isMaterial);
  document.body.classList.toggle("__viewing_pdf", isPdf);
  document.body.classList.toggle("__mat_two_col", twoColActive);

  const spreadBtn = document.getElementById("__mat_twocol_btn");
  if (spreadBtn) {
    spreadBtn.classList.toggle("active", twoColActive);
    spreadBtn.setAttribute("aria-pressed", twoColActive ? "true" : "false");
  }

  if (viewer) {
    viewer.hidden = !isMaterial;
  }

  // Deactivate all frames first
  leftFrames.forEach((f) => f.classList.remove("active"));
  rightFrames.forEach((f) => f.classList.remove("active"));

  // Prune iframes for removed materials
  const validIds = new Set((state.materials || []).map((m) => m.id));
  leftFrames.forEach((f, tid) => {
    if (!validIds.has(tid)) {
      f.remove();
      leftFrames.delete(tid);
    }
  });
  rightFrames.forEach((f, tid) => {
    if (!validIds.has(tid)) {
      f.remove();
      rightFrames.delete(tid);
    }
  });

  if (!mat) return;

  const lFrame = ensureLeftFrame(mat);
  if (lFrame) {
    lFrame.classList.add("active");
    if (!isPdf) {
      applyMaterialZoom(lFrame, state.materialZoom);
    }
  }

  if (twoColActive && lFrame) {
    const rFrame = ensureRightFrame(mat, lFrame);
    if (rFrame) {
      rFrame.classList.add("active");
      lockRightFrameOverflow(rFrame);
      applyMaterialZoom(rFrame, state.materialZoom);
      syncRightColumnScroll(lFrame, rFrame);
    }
  }
}

export function initMaterialsUi() {
  const spreadBtn = document.getElementById("__mat_twocol_btn");
  if (spreadBtn) {
    spreadBtn.addEventListener("click", toggleSpreadMode);
  }
}
