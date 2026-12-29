/**
 * Edit History sidebar, mobile history drawer, SPA revision switching (no shell reload),
 * and diff hunk Prev/Next navigation.
 */

import { DIRTY, scheduleRender, setState, state } from "./store.js";
import { focusDiffHunk, requestJumpToFirstDiff } from "./document.js";

export function selectRevision(rev, viewMode, { jumpToFirstDiff = false } = {}) {
  const nextRev = rev || "latest";
  const nextMode = viewMode || (nextRev === "clean" ? "clean" : "diff");
  const shouldJump = Boolean(jumpToFirstDiff && nextMode === "diff");
  requestJumpToFirstDiff(shouldJump);

  const url = new URL(window.location.href);
  if (nextRev === "latest" && nextMode === "diff") {
    url.searchParams.delete("rev");
  } else if (nextMode === "clean") {
    url.searchParams.set("rev", "clean");
  } else {
    url.searchParams.set("rev", nextRev);
  }
  history.pushState({ rev: nextRev, viewMode: nextMode }, "", url.toString());

  setState(
    {
      activeTab: "work",
      revision: nextRev,
      viewMode: nextMode,
      activeDiffIdx: 0,
    },
    DIRTY.DOC | DIRTY.CHROME | DIRTY.MATERIALS | (shouldJump ? DIRTY.LAYOUT : 0)
  );
}

export function stepDiffHunk(delta) {
  const total = (state.diffHunks || []).length;
  if (total === 0) return;
  focusDiffHunk(state.activeDiffIdx + delta);
  updateDiffNavLabel();
}

export function updateDiffNavLabel() {
  const nav = document.getElementById("__diff_nav");
  const label = document.getElementById("__diff_nav_label");
  if (!nav || !label) return;
  const total = (state.diffHunks || []).length;
  const show = state.viewMode === "diff" && total > 0 && state.activeTab === "work";
  nav.classList.toggle("visible", show);
  if (show) {
    const cur = Math.min(total, Math.max(1, state.activeDiffIdx + 1));
    label.textContent = `${cur} / ${total}`;
  }
}

export function renderHistory() {
  const listEl = document.getElementById("__hist_list");
  if (!listEl) return;

  listEl.innerHTML = "";

  // Clean View entry at top
  const cleanLi = document.createElement("li");
  const cleanA = document.createElement("a");
  cleanA.className = "hist-item";
  const isClean = state.viewMode === "clean";
  cleanA.href = `${state.apiBase || ""}/?rev=clean`;
  if (isClean) {
    cleanA.classList.add("active");
    cleanA.setAttribute("aria-current", "page");
  }
  cleanA.innerHTML = `<span>Clean View</span><span class="hist-meta">Latest draft without diff</span>`;
  cleanA.addEventListener("click", (e) => {
    e.preventDefault();
    selectRevision("clean", "clean");
    closeMobileDrawerIfOpen();
  });
  cleanLi.appendChild(cleanA);
  listEl.appendChild(cleanLi);

  const hist = Array.isArray(state.history) ? state.history : [];
  const newestId = hist.length > 0 ? hist[hist.length - 1].id : "";

  for (let i = hist.length - 1; i >= 0; i--) {
    const h = hist[i];
    const isLatestItem = i === hist.length - 1;
    const isSelected =
      state.viewMode === "diff" &&
      (state.revision === h.id ||
        state.revision === h.snapshotId ||
        (state.revision === "latest" && isLatestItem));

    const li = document.createElement("li");
    const a = document.createElement("a");
    a.className = `hist-item${isSelected ? " active" : ""}`;
    a.href = isLatestItem ? `${state.apiBase || ""}/` : `${state.apiBase || ""}/?rev=${encodeURIComponent(h.id)}`;
    if (isSelected) a.setAttribute("aria-current", "page");

    const titleSpan = document.createElement("span");
    const hashSpan = document.createElement("span");
    hashSpan.className = "hist-hash";
    hashSpan.textContent = isLatestItem ? `${h.short} (Latest)` : h.short;
    titleSpan.appendChild(hashSpan);

    const metaSpan = document.createElement("span");
    metaSpan.className = "hist-meta";
    metaSpan.textContent = h.time ? `${h.time} · ${h.summary}` : h.summary;

    a.appendChild(titleSpan);
    a.appendChild(metaSpan);

    a.addEventListener("click", (e) => {
      e.preventDefault();
      const targetRev = h.id === newestId ? "latest" : h.id;
      const targetMode = h.isRoot ? "clean" : "diff";
      selectRevision(targetRev, targetMode, { jumpToFirstDiff: targetMode === "diff" });
      closeMobileDrawerIfOpen();
    });

    li.appendChild(a);
    listEl.appendChild(li);
  }

  updateDiffNavLabel();
}

function closeMobileDrawerIfOpen() {
  const drawer = document.getElementById("__mobile_history_drawer");
  if (drawer && drawer.open) {
    drawer.close();
  }
}

export function initHistoryUi() {
  const prevBtn = document.getElementById("__diff_prev");
  const nextBtn = document.getElementById("__diff_next");
  if (prevBtn) prevBtn.addEventListener("click", () => stepDiffHunk(-1));
  if (nextBtn) nextBtn.addEventListener("click", () => stepDiffHunk(1));

  // Mobile history drawer shares #__history_nav seamlessly
  const menuBtn = document.getElementById("__mobile_menu_btn");
  const drawer = document.getElementById("__mobile_history_drawer");
  const drawerBody = document.getElementById("__mobile_drawer_body");
  const sidebar = document.getElementById("__history_sidebar");
  const historyNav = document.getElementById("__history_nav");

  if (menuBtn && drawer && drawerBody && sidebar && historyNav) {
    menuBtn.addEventListener("click", () => {
      drawerBody.appendChild(historyNav);
      menuBtn.setAttribute("aria-expanded", "true");
      drawer.showModal();
    });
    drawer.addEventListener("close", () => {
      sidebar.appendChild(historyNav);
      menuBtn.setAttribute("aria-expanded", "false");
    });
  }

  // Handle browser Back/Forward navigation within the current project
  window.addEventListener("popstate", () => {
    const m = window.location.pathname.match(/^(\/p\/[^/]+)(?:\/|$)/);
    const urlBase = m ? m[1] : "";
    if (urlBase !== state.apiBase) {
      // Cross-project popstate is handled by app.js switchProject()
      return;
    }
    const params = new URLSearchParams(window.location.search);
    const revParam = (params.get("rev") || "").trim();
    const tabParam = (params.get("tab") || "").trim();
    const nextRev = revParam || "latest";
    const nextMode = revParam === "clean" ? "clean" : "diff";
    const nextTab = tabParam && state.materials.some((mat) => mat.id === tabParam) ? tabParam : "work";
    setState(
      {
        activeTab: nextTab,
        revision: nextRev,
        viewMode: nextMode,
      },
      DIRTY.DOC | DIRTY.CHROME | DIRTY.MATERIALS
    );
  });
}
