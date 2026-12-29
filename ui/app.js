/**
 * Deterministic application boot, /__api/state hydration, SSE reconciliation,
 * shell controls (comboboxes, sliders, spotlight, shortcuts, tooltips, toasts, project bar),
 * and keyboard shortcuts.
 */

import {
  DIRTY,
  computeResolvedTheme,
  exposeTestSurface,
  getProjectPagesOn,
  loadGlobalPrefs,
  loadProjectSession,
  normalizePrintPrefsClient,
  registerRenderer,
  saveGlobalPrefs,
  saveProjectSession,
  scheduleRender,
  setProjectPagesOn,
  setState,
  state,
} from "./store.js";
import {
  initDraftResizeObserver,
  resetActiveZoom,
  stepActiveZoom,
} from "./zoom.js";
import {
  getDraftSource,
  layoutDraft,
  loadDraft,
  printCleanDraft,
  registerDocumentHooks,
  requestJumpToFirstDiff,
  scrollDocYIntoView,
  zoomOnlyDraft,
} from "./document.js";
import {
  fetchCommentsIfNewer,
  handleDraftClickForComment,
  handleSelectionUpdate,
  initCommentsUi,
  openNewCommentComposer,
  refreshHighlights,
  renderComments,
  registerToastFn,
} from "./comments.js";
import { initHistoryUi, renderHistory, selectRevision, stepDiffHunk, updateDiffNavLabel } from "./history.js";
import {
  clearMaterialFrames,
  getActiveMaterialKind,
  initMaterialsUi,
  registerMaterialHooks,
  renderMaterialTabs,
  renderMaterials,
  selectFileTabByIndex,
  stepFileTab,
  switchTab,
  syncMaterialThemes,
  toggleSpreadMode,
} from "./materials.js";

let eventSource = null;
let previewHideTimer = 0;
let previewingProjId = null;
let spotlightItems = [];
let spotlightActiveIdx = 0;
let spotlightMode = "commands";
let paperCombo = null;
let fontCombo = null;
let projectSwitchSeq = 0;

function detectApiBase() {
  const m = window.location.pathname.match(/^(\/p\/[^/]+)(?:\/|$)/);
  return m ? m[1] : "";
}

function isEditableTarget(target) {
  if (!target || target.nodeType !== Node.ELEMENT_NODE) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  return Boolean(target.isContentEditable);
}

/* ---------------- Tooltips ---------------- */

function initTooltips() {
  const tip = document.getElementById("__dg_tooltip");
  if (!tip) return;
  let activeEl = null;

  function showTip(el) {
    const text = el.getAttribute("data-dg-tooltip");
    if (!text) return;
    activeEl = el;
    tip.textContent = text;
    tip.hidden = false;
    const r = el.getBoundingClientRect();
    const tw = tip.offsetWidth || 120;
    const th = tip.offsetHeight || 28;
    let left = r.left + r.width / 2 - tw / 2;
    left = Math.max(8, Math.min(window.innerWidth - tw - 8, left));
    let top = r.bottom + 8;
    if (top + th > window.innerHeight - 8) {
      top = Math.max(8, r.top - th - 8);
    }
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
  }

  function hideTip() {
    activeEl = null;
    tip.hidden = true;
  }

  document.addEventListener("pointerover", (e) => {
    const el = e.target && e.target.closest ? e.target.closest("[data-dg-tooltip]") : null;
    if (el && el !== activeEl) showTip(el);
  });
  document.addEventListener("pointerout", (e) => {
    if (!activeEl) return;
    if (e.relatedTarget && activeEl.contains(e.relatedTarget)) return;
    hideTip();
  });
  document.addEventListener("focusin", (e) => {
    const el = e.target && e.target.closest ? e.target.closest("[data-dg-tooltip]") : null;
    if (el) showTip(el);
  });
  document.addEventListener("focusout", () => hideTip());
  document.addEventListener("scroll", () => hideTip(), true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hideTip();
  });
}

/* ---------------- Toasts & Notification History ---------------- */

function iconHrefForTone(tone) {
  if (tone === "danger") return "#__lucide-octagon-x";
  if (tone === "caution" || tone === "neutral") return "#__lucide-info";
  return "#__lucide-check";
}

function renderNotificationHistory() {
  const list = document.getElementById("__dg_toast_history_list");
  if (!list) return;
  list.innerHTML = "";
  if (state.notifications.length === 0) {
    const li = document.createElement("li");
    li.className = "__dg_toast_history_item";
    li.innerHTML = `<svg class="__dg_icon"><use href="#__lucide-info"></use></svg><div>No notifications yet.</div>`;
    list.appendChild(li);
    return;
  }
  for (let i = state.notifications.length - 1; i >= 0; i--) {
    const n = state.notifications[i];
    const li = document.createElement("li");
    li.className = "__dg_toast_history_item";
    const svg = `<svg class="__dg_icon __dg_toast_icon"><use href="${iconHrefForTone(n.tone)}"></use></svg>`;
    const body = document.createElement("div");
    const msgDiv = document.createElement("div");
    msgDiv.textContent = n.message;
    const timeDiv = document.createElement("div");
    timeDiv.className = "__dg_toast_history_time";
    timeDiv.textContent = n.time;
    body.appendChild(msgDiv);
    body.appendChild(timeDiv);
    li.innerHTML = svg;
    li.appendChild(body);
    list.appendChild(li);
  }
}

export function openNotificationHistory() {
  renderNotificationHistory();
  const dlg = document.getElementById("__dg_toast_history");
  if (dlg && typeof dlg.showModal === "function" && !dlg.open) {
    dlg.showModal();
  }
}

export function showToast(message, tone = "good") {
  const container = document.getElementById("__dg_toast_container");
  if (!container) return;
  const nowStr = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" });
  state.notifications.push({ message: String(message), tone, time: nowStr });
  if (state.notifications.length > 50) state.notifications.shift();

  container.classList.add("has-history");
  container.classList.remove("is-resting");

  const toast = document.createElement("div");
  toast.className = "__dg_toast";
  toast.dataset.tone = tone;

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "__dg_toast_main";
  btn.innerHTML =
    `<svg class="__dg_icon __dg_toast_icon" aria-hidden="true" focusable="false"><use href="${iconHrefForTone(tone)}"></use></svg>` +
    `<span class="__dg_toast_msg"></span>`;
  btn.querySelector(".__dg_toast_msg").textContent = String(message);
  btn.addEventListener("click", () => openNotificationHistory());

  toast.appendChild(btn);
  container.appendChild(toast);

  // Keep at most 4 stacked toast nodes in DOM
  while (container.children.length > 4) {
    container.firstElementChild.remove();
  }

  setTimeout(() => {
    toast.classList.add("is-archived");
    const hasFresh = Array.from(container.children).some((el) => !el.classList.contains("is-archived"));
    if (!hasFresh) {
      container.classList.add("is-resting");
    }
  }, 4000);
}

/* ---------------- Theme Engine ---------------- */

const THEME_CYCLE = ["device", "light", "dark"];

function nextThemeMode(cur) {
  const idx = THEME_CYCLE.indexOf(cur);
  return THEME_CYCLE[(idx + 1) % THEME_CYCLE.length];
}

function themeLabelFor(mode) {
  if (mode === "light") return "Theme: Light (click for Dark)";
  if (mode === "dark") return "Theme: Dark (click for Device)";
  return "Theme: Device (click for Light)";
}

function themeIconFor(mode) {
  if (mode === "light") return "#__lucide-sun";
  if (mode === "dark") return "#__lucide-moon";
  return "#__lucide-monitor";
}

function renderTheme() {
  state.resolvedTheme = computeResolvedTheme(state.themeMode);
  document.documentElement.dataset.theme = state.resolvedTheme;
  document.documentElement.dataset.themeMode = state.themeMode;

  const btn = document.getElementById("__mat_dark_btn");
  if (btn) {
    btn.dataset.themeMode = state.themeMode;
    const label = themeLabelFor(state.themeMode);
    btn.setAttribute("aria-label", label);
    btn.setAttribute("data-dg-tooltip", label);
    const useEl = btn.querySelector("use");
    if (useEl) useEl.setAttribute("href", themeIconFor(state.themeMode));
  }

  const frame = document.getElementById("__draft_frame");
  if (frame && frame.contentDocument && frame.contentDocument.documentElement) {
    frame.contentDocument.documentElement.dataset.theme = state.resolvedTheme;
  }

  syncMaterialThemes();
}

function cycleTheme() {
  const next = nextThemeMode(state.themeMode);
  setState({ themeMode: next, resolvedTheme: computeResolvedTheme(next) }, DIRTY.THEME);
  saveGlobalPrefs();
}

/* ---------------- Custom Comboboxes & Page Settings ---------------- */

function createCombobox({ inputId, listId, hiddenId, options, onSelect }) {
  const input = document.getElementById(inputId);
  const list = document.getElementById(listId);
  const hidden = document.getElementById(hiddenId);
  const live = document.getElementById("__dg_combo_live");
  if (!input || !list || !hidden) return null;

  let currentVal = hidden.value;
  let filtered = options.slice();
  let activeIdx = 0;
  let isOpen = false;

  function labelFor(val) {
    const found = options.find((o) => o.value === val);
    return found ? found.label : "";
  }

  function renderOptions() {
    list.innerHTML = "";
    if (filtered.length === 0) {
      const li = document.createElement("li");
      li.className = "__dg_combo_empty";
      li.textContent = "No matching options";
      list.appendChild(li);
      return;
    }
    filtered.forEach((opt, idx) => {
      const li = document.createElement("li");
      li.id = `${listId}_opt_${idx}`;
      li.className = `__dg_combo_option${opt.value === currentVal ? " selected" : ""}${idx === activeIdx ? " active" : ""}`;
      li.dataset.value = opt.value;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", opt.value === currentVal ? "true" : "false");
      li.textContent = opt.label;
      li.addEventListener("mousedown", (e) => {
        e.preventDefault();
      });
      li.addEventListener("click", (e) => {
        e.preventDefault();
        commit(opt.value);
      });
      list.appendChild(li);
    });
    if (filtered[activeIdx]) {
      input.setAttribute("aria-activedescendant", `${listId}_opt_${activeIdx}`);
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  function open(filterText = "") {
    const q = filterText.trim().toLowerCase();
    filtered = q ? options.filter((o) => o.label.toLowerCase().includes(q) || o.value.toLowerCase().includes(q)) : options.slice();
    const curIdx = filtered.findIndex((o) => o.value === currentVal);
    activeIdx = curIdx >= 0 ? curIdx : 0;
    isOpen = true;
    list.classList.add("open");
    input.setAttribute("aria-expanded", "true");
    renderOptions();
    if (live) live.textContent = `${filtered.length} options available`;
  }

  function close(restore = true) {
    isOpen = false;
    list.classList.remove("open");
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    if (restore) {
      input.value = labelFor(currentVal);
    }
  }

  function commit(val) {
    currentVal = val;
    hidden.value = val;
    input.value = labelFor(val);
    close(false);
    if (onSelect) onSelect(val);
  }

  function setValue(val) {
    currentVal = val;
    hidden.value = val;
    if (!isOpen) input.value = labelFor(val);
  }

  input.addEventListener("focus", () => {
    input.select();
    open("");
  });
  input.addEventListener("click", () => {
    if (!isOpen) open("");
  });
  input.addEventListener("input", () => {
    open(input.value);
  });
  input.addEventListener("blur", () => {
    setTimeout(() => {
      if (isOpen) close(true);
    }, 120);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (!isOpen) open("");
      else if (filtered.length > 0) {
        activeIdx = (activeIdx + 1) % filtered.length;
        renderOptions();
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (!isOpen) open("");
      else if (filtered.length > 0) {
        activeIdx = (activeIdx - 1 + filtered.length) % filtered.length;
        renderOptions();
      }
    } else if (e.key === "Enter") {
      if (isOpen && filtered[activeIdx]) {
        e.preventDefault();
        commit(filtered[activeIdx].value);
      }
    } else if (e.key === "Escape") {
      if (isOpen) {
        e.preventDefault();
        e.stopPropagation();
        close(true);
      }
    }
  });

  setValue(currentVal);
  return { setValue, close };
}

function updateRangeProgress(inputEl) {
  if (!inputEl) return;
  const min = parseFloat(inputEl.min);
  const max = parseFloat(inputEl.max);
  const val = parseFloat(inputEl.value);
  if (!Number.isFinite(min) || !Number.isFinite(max) || max <= min || !Number.isFinite(val)) return;
  const pct = Math.max(0, Math.min(100, ((val - min) / (max - min)) * 100));
  inputEl.style.setProperty("--range-progress", `${pct.toFixed(2)}%`);
}

function syncPageSettingsUi() {
  const p = state.printPrefs;
  if (paperCombo) paperCombo.setValue(p.paper);
  if (fontCombo) fontCombo.setValue(p.font);

  const sizeEl = document.getElementById("__ps_size");
  const sizeVal = document.getElementById("__ps_size_val");
  if (sizeEl && sizeVal) {
    sizeEl.value = p.size !== null ? String(p.size) : "12";
    sizeVal.textContent = p.size !== null ? `${p.size.toFixed(1)} pt` : "Default";
    updateRangeProgress(sizeEl);
  }

  const lineEl = document.getElementById("__ps_line");
  const lineVal = document.getElementById("__ps_line_val");
  if (lineEl && lineVal) {
    lineEl.value = p.line !== null ? String(p.line) : "1.6";
    lineVal.textContent = p.line !== null ? p.line.toFixed(2) : "Default";
    updateRangeProgress(lineEl);
  }

  const marginEl = document.getElementById("__ps_margin");
  const marginVal = document.getElementById("__ps_margin_val");
  if (marginEl && marginVal) {
    marginEl.value = String(p.margin);
    marginVal.textContent = `${p.margin.toFixed(2)} in`;
    updateRangeProgress(marginEl);
  }
}

function setPageSettingsOpen(open) {
  const panel = document.getElementById("__page_settings_panel");
  const btn = document.getElementById("__page_settings_btn");
  if (!panel || !btn) return;
  const next = Boolean(open) && state.pagesOn;
  panel.classList.toggle("open", next);
  btn.classList.toggle("open", next);
  btn.setAttribute("aria-expanded", next ? "true" : "false");
  if (next) syncPageSettingsUi();
}

function initPageSettingsUi() {
  const cfg = state.printConfig;
  if (!cfg) return;

  const paperOptions = Object.entries(cfg.papers).map(([value, spec]) => ({ value, label: spec.label }));
  const fontOptions = Object.entries(cfg.fonts).map(([value, spec]) => ({ value, label: spec.label }));

  paperCombo = createCombobox({
    inputId: "__ps_paper_input",
    listId: "__ps_paper_list",
    hiddenId: "__ps_paper",
    options: paperOptions,
    onSelect(val) {
      state.printPrefs = normalizePrintPrefsClient({ ...state.printPrefs, paper: val }, cfg);
      saveGlobalPrefs();
      scheduleRender(DIRTY.LAYOUT | DIRTY.CHROME);
    },
  });

  fontCombo = createCombobox({
    inputId: "__ps_font_input",
    listId: "__ps_font_list",
    hiddenId: "__ps_font",
    options: fontOptions,
    onSelect(val) {
      state.printPrefs = normalizePrintPrefsClient({ ...state.printPrefs, font: val }, cfg);
      saveGlobalPrefs();
      scheduleRender(DIRTY.LAYOUT | DIRTY.CHROME);
    },
  });

  const sizeEl = document.getElementById("__ps_size");
  const lineEl = document.getElementById("__ps_line");
  const marginEl = document.getElementById("__ps_margin");
  if (sizeEl && cfg.uiLimits.size) {
    sizeEl.min = String(cfg.uiLimits.size.min);
    sizeEl.max = String(cfg.uiLimits.size.max);
    sizeEl.step = String(cfg.uiLimits.size.step);
    sizeEl.addEventListener("input", () => {
      const val = parseFloat(sizeEl.value);
      state.printPrefs = normalizePrintPrefsClient({ ...state.printPrefs, size: val }, cfg);
      saveGlobalPrefs();
      syncPageSettingsUi();
      scheduleRender(DIRTY.LAYOUT);
    });
  }
  if (lineEl && cfg.uiLimits.line) {
    lineEl.min = String(cfg.uiLimits.line.min);
    lineEl.max = String(cfg.uiLimits.line.max);
    lineEl.step = String(cfg.uiLimits.line.step);
    lineEl.addEventListener("input", () => {
      const val = parseFloat(lineEl.value);
      state.printPrefs = normalizePrintPrefsClient({ ...state.printPrefs, line: val }, cfg);
      saveGlobalPrefs();
      syncPageSettingsUi();
      scheduleRender(DIRTY.LAYOUT);
    });
  }
  if (marginEl && cfg.uiLimits.margin) {
    marginEl.min = String(cfg.uiLimits.margin.min);
    marginEl.max = String(cfg.uiLimits.margin.max);
    marginEl.step = String(cfg.uiLimits.margin.step);
    marginEl.addEventListener("input", () => {
      const val = parseFloat(marginEl.value);
      state.printPrefs = normalizePrintPrefsClient({ ...state.printPrefs, margin: val }, cfg);
      saveGlobalPrefs();
      syncPageSettingsUi();
      scheduleRender(DIRTY.LAYOUT);
    });
  }

  const resetBtn = document.getElementById("__ps_reset_btn");
  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      state.printPrefs = { ...cfg.defaults };
      saveGlobalPrefs();
      syncPageSettingsUi();
      scheduleRender(DIRTY.LAYOUT | DIRTY.CHROME);
    });
  }

  const settingsBtn = document.getElementById("__page_settings_btn");
  const settingsPanel = document.getElementById("__page_settings_panel");
  if (settingsBtn && settingsPanel) {
    settingsBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      setPageSettingsOpen(!settingsPanel.classList.contains("open"));
    });
    document.addEventListener("click", (e) => {
      if (!settingsPanel.classList.contains("open")) return;
      if (settingsPanel.contains(e.target) || settingsBtn.contains(e.target)) return;
      setPageSettingsOpen(false);
    });
  }

  syncPageSettingsUi();
}

/* ---------------- Project Bar & Hover Preview Bar ---------------- */

function hideProjectPreview() {
  const bar = document.getElementById("__proj_preview_bar");
  if (!bar) return;
  bar.classList.remove("open");
  bar.setAttribute("aria-hidden", "true");
  previewingProjId = null;
  document.querySelectorAll("#__project_tablist button.proj-tab.previewing").forEach((b) => {
    b.classList.remove("previewing");
  });
}

function showProjectPreview(proj, triggerBtn) {
  const bar = document.getElementById("__proj_preview_bar");
  const label = document.getElementById("__proj_preview_label");
  const list = document.getElementById("__proj_preview_list");
  if (!bar || !label || !list || !proj) return;

  clearTimeout(previewHideTimer);
  previewingProjId = proj.id;
  document.querySelectorAll("#__project_tablist button.proj-tab").forEach((b) => {
    b.classList.toggle("previewing", b === triggerBtn);
  });

  label.textContent = proj.title;
  list.innerHTML = "";

  const workA = document.createElement("a");
  workA.className = "preview-tab is-work";
  workA.href = proj.url;
  workA.textContent = "My Work";
  workA.addEventListener("click", (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    hideProjectPreview();
    switchProject(proj.id, { tab: "work" });
  });
  list.appendChild(workA);

  (proj.materials || []).forEach((m) => {
    const a = document.createElement("a");
    a.className = "preview-tab";
    a.href = `${proj.url}?tab=${encodeURIComponent(m.id)}`;
    a.textContent = m.title;
    a.addEventListener("click", (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
      e.preventDefault();
      hideProjectPreview();
      switchProject(proj.id, { tab: m.id });
    });
    list.appendChild(a);
  });

  bar.classList.add("open");
  bar.setAttribute("aria-hidden", "false");
}

function renderProjectBar() {
  const bar = document.getElementById("__project_bar");
  const tablist = document.getElementById("__project_tablist");
  const utilities = document.getElementById("__page_utilities");
  const projSlot = document.getElementById("__proj_utilities_slot");
  const topSlot = document.getElementById("__top_utilities_slot");
  if (!bar || !tablist) return;

  const show = state.multiProject && Array.isArray(state.projects) && state.projects.length > 0;
  document.documentElement.classList.toggle("has-project-bar", show);
  bar.hidden = !show;

  if (utilities && projSlot && topSlot) {
    if (show && utilities.parentElement !== projSlot) {
      projSlot.appendChild(utilities);
    } else if (!show && utilities.parentElement !== topSlot) {
      topSlot.appendChild(utilities);
    }
  }

  if (!show) {
    hideProjectPreview();
    return;
  }

  tablist.innerHTML = "";
  const curId = state.project ? state.project.id : "";
  const projBtns = [];

  state.projects.forEach((proj) => {
    const btn = document.createElement("button");
    btn.type = "button";
    const isCurrent = proj.id === curId;
    btn.className = `proj-tab${isCurrent ? " active" : ""}${proj.id === previewingProjId ? " previewing" : ""}`;
    btn.dataset.project = proj.id;
    btn.setAttribute("role", "tab");
    btn.setAttribute("aria-selected", isCurrent ? "true" : "false");
    btn.tabIndex = isCurrent ? 0 : -1;
    btn.textContent = proj.title;

    btn.addEventListener("click", () => {
      if (!isCurrent) {
        hideProjectPreview();
        switchProject(proj.id);
      }
    });
    if (!isCurrent) {
      btn.addEventListener("pointerenter", () => showProjectPreview(proj, btn));
      btn.addEventListener("focus", () => showProjectPreview(proj, btn));
      btn.addEventListener("pointerleave", () => {
        clearTimeout(previewHideTimer);
        previewHideTimer = setTimeout(hideProjectPreview, 180);
      });
    } else {
      btn.addEventListener("pointerenter", () => hideProjectPreview());
    }
    tablist.appendChild(btn);
    projBtns.push(btn);
  });

  projBtns.forEach((btn, idx) => {
    btn.addEventListener("keydown", (e) => {
      let nextIdx = -1;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % projBtns.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + projBtns.length) % projBtns.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = projBtns.length - 1;
      if (nextIdx >= 0) {
        e.preventDefault();
        projBtns[nextIdx].focus();
      }
    });
  });
}

function stepProject(delta) {
  if (!state.multiProject || !Array.isArray(state.projects) || state.projects.length <= 1) return false;
  const curId = state.project ? state.project.id : "";
  const curIdx = Math.max(0, state.projects.findIndex((p) => p.id === curId));
  const nextIdx = (curIdx + delta + state.projects.length) % state.projects.length;
  const target = state.projects[nextIdx];
  if (target && target.id && target.id !== curId) {
    hideProjectPreview();
    switchProject(target.id);
    return true;
  }
  return false;
}

function selectProjectByIndex(zeroIdx) {
  if (!state.multiProject || !Array.isArray(state.projects)) return false;
  if (zeroIdx < 0 || zeroIdx >= state.projects.length) return false;
  const target = state.projects[zeroIdx];
  const curId = state.project ? state.project.id : "";
  if (target && target.id && target.id !== curId) {
    hideProjectPreview();
    switchProject(target.id);
    return true;
  }
  return false;
}

/**
 * Smooth zero-reload SPA assignment switch (no white page flash).
 * Fetches target /p/<pid>/__api/state first, swaps state, resets material iframes,
 * reconnects SSE, updates URL via pushState, and renders in place.
 */
async function switchProject(targetId, { tab = null, rev = null, pushHistory = true } = {}) {
  if (!state.multiProject || !targetId) return;
  const targetProj = (state.projects || []).find((p) => p.id === targetId);
  if (!targetProj) return;

  const targetApiBase = `/p/${encodeURIComponent(targetProj.id)}`;
  const reqSeq = ++projectSwitchSeq;

  let data;
  try {
    const res = await fetch(`${targetApiBase}/__api/state`, { cache: "no-store" });
    if (!res.ok) {
      window.location.href = targetProj.url;
      return;
    }
    data = await res.json();
  } catch {
    window.location.href = targetProj.url;
    return;
  }
  if (reqSeq !== projectSwitchSeq) return;

  clearMaterialFrames();
  requestJumpToFirstDiff(false);

  state.apiBase = targetApiBase;
  state.multiProject = Boolean(data.multiProject);
  state.gitEnabled = Boolean(data.gitEnabled);
  state.projects = Array.isArray(data.projects) ? data.projects : state.projects;
  state.project = data.project || { id: targetProj.id, title: targetProj.title, apiBase: targetApiBase, pageUrl: targetProj.url };
  state.author = data.author || state.author;
  state.history = Array.isArray(data.history) ? data.history : [];
  state.comments = Array.isArray(data.comments) ? data.comments : [];
  state.materials = Array.isArray(data.materials) ? data.materials : [];
  state.activeCommentId = null;
  state.activeDiffIdx = 0;
  state.loadedDocKey = "";
  state.loadedSnapshotId = "";
  state.slices = [];
  state.sheetTops = [];

  const v = data.versions || {};
  state.seenVersions = {
    boot: v.boot || state.seenVersions.boot,
    shell: v.shell || state.seenVersions.shell,
    projects: v.projects || state.seenVersions.projects,
    doc: Number(v.doc) || 1,
    comments: Number(v.comments) || 1,
    materials: Number(v.materials) || 1,
  };
  state.appliedVersions = {
    doc: state.seenVersions.doc,
    comments: state.seenVersions.comments,
    materials: state.seenVersions.materials,
  };

  const sess = loadProjectSession();
  const desiredTab = tab !== null ? tab : (sess.activeTab || "work");
  state.activeTab =
    desiredTab === "work" || state.materials.some((m) => m.id === desiredTab) ? desiredTab : "work";

  if (rev === "clean") {
    state.revision = "clean";
    state.viewMode = "clean";
  } else if (rev) {
    state.revision = rev;
    state.viewMode = "diff";
  } else {
    state.revision = "latest";
    state.viewMode = "diff";
  }

  state.commentFilter =
    sess.commentFilter === "open" || sess.commentFilter === "resolved" || sess.commentFilter === "all"
      ? sess.commentFilter
      : "open";
  state.spreadMode = Boolean(sess.spreadMode);
  state.pagesOn = getProjectPagesOn();
  if (!state.pagesOn) setPageSettingsOpen(false);

  if (state.project && state.project.title) {
    document.title = `${state.project.title} - Live Preview`;
  }

  if (pushHistory) {
    const nextUrl = new URL(targetProj.url, window.location.origin);
    if (state.viewMode === "clean") nextUrl.searchParams.set("rev", "clean");
    else if (state.revision && state.revision !== "latest") nextUrl.searchParams.set("rev", state.revision);
    if (state.activeTab !== "work") nextUrl.searchParams.set("tab", state.activeTab);
    history.pushState({ projectId: targetProj.id }, "", nextUrl.toString());
  }

  saveProjectSession();
  connectEvents();

  const scrollEl = document.getElementById("__doc_scroll");
  if (scrollEl) scrollEl.scrollTop = 0;

  // Hide stale comment composer / selection popover across projects
  const selBtn = document.getElementById("__selection_comment_btn");
  if (selBtn) selBtn.style.display = "none";
  const newBox = document.getElementById("__new_comment_box");
  if (newBox) newBox.hidden = true;

  scheduleRender(DIRTY.THEME | DIRTY.CHROME | DIRTY.DOC | DIRTY.COMMENTS | DIRTY.MATERIALS);
}

function initProjectPreviewBar() {
  const bar = document.getElementById("__proj_preview_bar");
  if (!bar) return;
  bar.addEventListener("pointerenter", () => clearTimeout(previewHideTimer));
  bar.addEventListener("pointerleave", () => {
    clearTimeout(previewHideTimer);
    previewHideTimer = setTimeout(hideProjectPreview, 160);
  });
}

/* ---------------- Exports ---------------- */

async function triggerPdfExport() {
  const btn = document.getElementById("__export_pdf_btn");
  const p = state.printPrefs;
  const params = new URLSearchParams();
  params.set("rev", state.loadedSnapshotId || "clean");
  params.set("paper", p.paper || "letter");
  params.set("font", p.font || "default");
  params.set("margin", String(p.margin ?? 1.0));
  if (p.size !== null && p.size !== undefined) params.set("size", String(p.size));
  if (p.line !== null && p.line !== undefined) params.set("line", String(p.line));

  const url = `${state.apiBase}/__export.pdf?${params.toString()}`;
  const origHtml = btn ? btn.innerHTML : "PDF";
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = `<svg class="__dg_icon __dg_spinner"><use href="#__lucide-loader-circle"></use></svg><span>PDF</span>`;
  }
  try {
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      showToast(err.error || "PDF export failed", "danger");
      return;
    }
    const blob = await res.blob();
    const disp = res.headers.get("Content-Disposition") || "";
    const m = disp.match(/filename="([^"]+)"/);
    const filename = m ? m[1] : "document.pdf";
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
    showToast(`Exported ${filename}`, "good");
  } catch {
    showToast("PDF export failed", "danger");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = origHtml;
    }
  }
}

function triggerGitExport() {
  if (!state.gitEnabled) {
    showToast("Git history is disabled for this project", "caution");
    return;
  }
  window.location.href = `${state.apiBase}/__export.git.zip`;
  showToast("Downloading Git history archive", "good");
}

function triggerMarkdownExport() {
  const rev = state.loadedSnapshotId || "clean";
  window.location.href = `${state.apiBase}/__export.md?rev=${encodeURIComponent(rev)}`;
  showToast("Downloading Markdown export", "good");
}

/* ---------------- Spotlight & Shortcuts ---------------- */

function buildSpotlightDestinations() {
  const dests = [];
  dests.push({
    label: "File: My Work",
    shortcut: ["Alt", "1"],
    keywords: "work draft document tab file",
    run: () => switchTab("work"),
  });
  (state.materials || []).forEach((m, idx) => {
    const keyNum = idx + 2 <= 9 ? String(idx + 2) : idx + 2 === 10 ? "0" : null;
    dests.push({
      label: `File: ${m.title}`,
      shortcut: keyNum ? ["Alt", keyNum] : undefined,
      keywords: `material tab file ${m.title} ${m.file}`,
      run: () => switchTab(m.id),
    });
  });
  (state.projects || []).forEach((p, idx) => {
    const isCurrent = state.project && p.id === state.project.id;
    const keyNum = idx + 1 <= 9 ? String(idx + 1) : null;
    dests.push({
      label: isCurrent ? `Assignment: ${p.title} (Current)` : `Assignment: ${p.title}`,
      shortcut: keyNum ? ["Alt", "Shift", keyNum] : undefined,
      keywords: `project assignment ${p.title} ${p.id}`,
      run: () => {
        if (!isCurrent) switchProject(p.id);
      },
    });
  });
  const src = getDraftSource();
  if (src) {
    const srcTop = src.getBoundingClientRect().top;
    src.querySelectorAll("h1, h2, h3").forEach((h) => {
      const text = (h.textContent || "").trim();
      if (!text) return;
      const docY = h.getBoundingClientRect().top - srcTop;
      dests.push({
        label: `Section: ${text}`,
        keywords: `heading section ${text}`,
        run: () => {
          if (state.activeTab !== "work") switchTab("work");
          requestAnimationFrame(() => scrollDocYIntoView(docY, "start", 48));
        },
      });
    });
  }
  dests.push({
    label: "Clean View (latest without diff)",
    keywords: "clean revision diff",
    run: () => selectRevision("clean", "clean"),
  });
  return dests;
}

function buildSpotlightCommands() {
  const cmds = [];

  cmds.push({
    label: "Jump to...",
    shortcut: ["Alt", "J"],
    keywords: "jump goto tab project material destination",
    keepOpen: true,
    run: () => switchSpotlightMode("destinations"),
  });

  cmds.push({
    label: "Export as Markdown",
    shortcut: ["Alt", "Shift", "M"],
    keywords: "export download markdown md",
    run: () => triggerMarkdownExport(),
  });
  cmds.push({
    label: "Export as PDF",
    shortcut: ["Alt", "Shift", "P"],
    keywords: "export download pdf",
    run: () => triggerPdfExport(),
  });
  if (state.gitEnabled) {
    cmds.push({
      label: "Export Git history (.zip)",
      shortcut: ["Alt", "Shift", "G"],
      keywords: "export download git zip history",
      run: () => triggerGitExport(),
    });
  }

  cmds.push({
    label: "Cycle theme (Light / Dark / Device)",
    shortcut: ["Alt", "Shift", "T"],
    keywords: "theme dark light device mode",
    run: () => cycleTheme(),
  });

  cmds.push({
    label: state.pagesOn ? "Disable Pages preview (Pages: Off)" : "Enable Pages preview (Pages: On)",
    shortcut: ["Alt", "Shift", "B"],
    keywords: "pages pagination breaks layout",
    run: () => togglePagesMode(),
  });

  if (state.pagesOn) {
    cmds.push({
      label: "Open Page Layout Settings",
      keywords: "paper margin font size line height settings",
      run: () => setPageSettingsOpen(true),
    });
  }

  cmds.push({
    label: state.historyOpen ? "Hide Edit History sidebar" : "Show Edit History sidebar",
    shortcut: ["Alt", "Shift", "H"],
    keywords: "history sidebar panel",
    run: () => toggleHistorySidebar(),
  });

  cmds.push({
    label: state.commentsOpen ? "Hide Comments sidebar" : "Show Comments sidebar",
    shortcut: ["Alt", "Shift", "C"],
    keywords: "comments sidebar panel",
    run: () => toggleCommentsSidebar(),
  });

  cmds.push({
    label: "Next file tab",
    shortcut: ["Alt", "→"],
    keywords: "next file tab switch",
    run: () => stepFileTab(1),
  });
  cmds.push({
    label: "Previous file tab",
    shortcut: ["Alt", "←"],
    keywords: "previous file tab switch",
    run: () => stepFileTab(-1),
  });
  if (state.multiProject && state.projects.length > 1) {
    cmds.push({
      label: "Next assignment",
      shortcut: ["Alt", "Shift", "→"],
      keywords: "next assignment project switch",
      run: () => stepProject(1),
    });
    cmds.push({
      label: "Previous assignment",
      shortcut: ["Alt", "Shift", "←"],
      keywords: "previous assignment project switch",
      run: () => stepProject(-1),
    });
  }

  cmds.push({
    label: "Add new comment",
    keywords: "comment annotate note",
    run: () => openNewCommentComposer(null),
  });

  cmds.push({
    label: "Zoom in",
    shortcut: ["Ctrl", "+"],
    keywords: "zoom magnify larger",
    run: () => stepActiveZoom(10),
  });
  cmds.push({
    label: "Zoom out",
    shortcut: ["Ctrl", "-"],
    keywords: "zoom shrink smaller",
    run: () => stepActiveZoom(-10),
  });
  cmds.push({
    label: "Reset zoom to 100%",
    shortcut: ["Ctrl", "0"],
    keywords: "zoom reset 100",
    run: () => resetActiveZoom(),
  });

  if (state.activeTab !== "work" && getActiveMaterialKind() !== "pdf") {
    cmds.push({
      label: state.spreadMode ? "Exit double column view" : "Enter double column view",
      keywords: "spread columns side by side",
      run: () => toggleSpreadMode(),
    });
  }

  cmds.push({
    label: "Print clean document",
    shortcut: ["Ctrl", "P"],
    keywords: "print clean pdf",
    run: () => printCleanDraft(),
  });
  cmds.push({
    label: "Notification history",
    keywords: "toast alerts notifications log",
    run: () => openNotificationHistory(),
  });
  cmds.push({
    label: "Keyboard shortcuts",
    shortcut: ["?"],
    keywords: "shortcuts keys help",
    run: () => openShortcutsDialog(),
  });

  return cmds;
}

function switchSpotlightMode(mode) {
  spotlightMode = mode === "destinations" ? "destinations" : "commands";
  spotlightActiveIdx = 0;
  const input = document.getElementById("__spotlight_input");
  if (input) {
    input.value = "";
    if (spotlightMode === "destinations") {
      input.setAttribute("aria-label", "Jump to a destination");
      input.placeholder = "Jump to a destination...";
    } else {
      input.setAttribute("aria-label", "Search and commands");
      input.placeholder = "Search commands...";
    }
    input.focus();
  }
  renderSpotlightList("");
}

function renderSpotlightList(query) {
  const list = document.getElementById("__spotlight_results");
  if (!list) return;
  const q = String(query || "").trim().toLowerCase();
  const all = spotlightMode === "destinations" ? buildSpotlightDestinations() : buildSpotlightCommands();
  spotlightItems = q
    ? all.filter((c) => c.label.toLowerCase().includes(q) || (c.keywords || "").toLowerCase().includes(q))
    : all;
  if (spotlightActiveIdx >= spotlightItems.length) spotlightActiveIdx = 0;

  list.innerHTML = "";
  if (spotlightItems.length === 0) {
    const li = document.createElement("li");
    li.className = "__dg_spotlight_empty";
    li.textContent = "No matching commands";
    list.appendChild(li);
    return;
  }

  spotlightItems.forEach((cmd, idx) => {
    const li = document.createElement("li");
    li.className = `__dg_spotlight_option${idx === spotlightActiveIdx ? " active" : ""}`;
    li.dataset.idx = String(idx);
    li.setAttribute("role", "option");
    li.setAttribute("aria-selected", idx === spotlightActiveIdx ? "true" : "false");

    const lbl = document.createElement("span");
    lbl.className = "__dg_spotlight_label";
    lbl.textContent = cmd.label;
    li.appendChild(lbl);

    if (cmd.shortcut && cmd.shortcut.length) {
      const keys = document.createElement("span");
      keys.className = "__dg_shortcut_keys";
      cmd.shortcut.forEach((k) => {
        const kbd = document.createElement("kbd");
        kbd.className = "__dg_kbd";
        kbd.textContent = k;
        keys.appendChild(kbd);
      });
      li.appendChild(keys);
    }

    li.addEventListener("click", () => {
      if (!cmd.keepOpen) closeSpotlight();
      cmd.run();
    });
    list.appendChild(li);
  });
}

function openSpotlight(mode = "commands") {
  const dlg = document.getElementById("__spotlight_dialog");
  const input = document.getElementById("__spotlight_input");
  if (!dlg || !input) return;
  window.focus();
  if (!dlg.open) dlg.showModal();
  switchSpotlightMode(mode);
  input.focus();
}

function closeSpotlight() {
  const dlg = document.getElementById("__spotlight_dialog");
  if (dlg && dlg.open) dlg.close();
}

function initSpotlightUi() {
  const trigger = document.getElementById("__spotlight_trigger");
  const input = document.getElementById("__spotlight_input");
  if (trigger) trigger.addEventListener("click", openSpotlight);
  if (input) {
    input.addEventListener("input", () => {
      spotlightActiveIdx = 0;
      renderSpotlightList(input.value);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (spotlightItems.length > 0) {
          spotlightActiveIdx = (spotlightActiveIdx + 1) % spotlightItems.length;
          renderSpotlightList(input.value);
        }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (spotlightItems.length > 0) {
          spotlightActiveIdx = (spotlightActiveIdx - 1 + spotlightItems.length) % spotlightItems.length;
          renderSpotlightList(input.value);
        }
      } else if (e.key === "Enter") {
        if (spotlightItems[spotlightActiveIdx]) {
          e.preventDefault();
          const item = spotlightItems[spotlightActiveIdx];
          if (!item.keepOpen) closeSpotlight();
          item.run();
        }
      }
    });
  }
}

const SHORTCUT_ITEMS = [
  { label: "Search and commands", keys: ["Ctrl", "K"] },
  { label: "Jump to file, section, or assignment", keys: ["Alt", "J"] },
  { label: "Jump to file tab 1..9 (0 = 10th)", keys: ["1..0", "or", "Alt", "1..0"] },
  { label: "Previous / next file tab", keys: ["[ / ]", "or", "Alt", "← / →"] },
  { label: "Jump to assignment 1..9", keys: ["Shift", "1..9", "or", "Alt", "Shift", "1..9"] },
  { label: "Previous / next assignment", keys: ["{ / }", "or", "Alt", "Shift", "← / →"] },
  { label: "Previous / next diff edit", keys: ["Alt", "↑ / ↓"] },
  { label: "Toggle Pages preview", keys: ["Alt", "Shift", "B"] },
  { label: "Toggle Edit History sidebar", keys: ["Alt", "Shift", "H"] },
  { label: "Toggle Comments sidebar", keys: ["Alt", "Shift", "C"] },
  { label: "Cycle theme (Device / Light / Dark)", keys: ["Alt", "Shift", "T"] },
  { label: "Toggle double column (HTML files)", keys: ["Alt", "Shift", "D"] },
  { label: "Export clean PDF", keys: ["Alt", "Shift", "P"] },
  { label: "Export Markdown", keys: ["Alt", "Shift", "M"] },
  { label: "Export Git history", keys: ["Alt", "Shift", "G"] },
  { label: "Print clean document", keys: ["Ctrl", "P"] },
  { label: "Submit comment or reply", keys: ["Ctrl", "Enter"] },
  { label: "Zoom in / out / reset", keys: ["Ctrl", "+ / - / 0"] },
  { label: "Keyboard shortcuts", keys: ["?", "or", "Alt", "/"] },
  { label: "Close popover or dialog", keys: ["Esc"] },
];

function openShortcutsDialog() {
  const dlg = document.getElementById("__shortcuts_dialog");
  const list = document.getElementById("__shortcuts_list");
  if (!dlg || !list) return;
  list.innerHTML = "";
  SHORTCUT_ITEMS.forEach((item) => {
    const row = document.createElement("div");
    row.className = "__dg_shortcut_row";
    const dt = document.createElement("dt");
    dt.textContent = item.label;
    const dd = document.createElement("dd");
    item.keys.forEach((k) => {
      const kbd = document.createElement("kbd");
      kbd.className = "__dg_kbd";
      kbd.textContent = k;
      dd.appendChild(kbd);
    });
    row.appendChild(dt);
    row.appendChild(dd);
    list.appendChild(row);
  });
  window.focus();
  if (!dlg.open) dlg.showModal();
}

function initDialogDismiss() {
  document.querySelectorAll("[data-dialog-close]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const dlg = btn.closest("dialog");
      if (dlg && dlg.open) dlg.close();
    });
  });
  document.querySelectorAll("dialog.__dg_dialog").forEach((dlg) => {
    dlg.addEventListener("click", (e) => {
      if (e.target === dlg && dlg.open) dlg.close();
    });
  });
}

/* ---------------- Shell Chrome Controls & Shortcuts ---------------- */

function togglePagesMode() {
  const next = !state.pagesOn;
  if (!next) setPageSettingsOpen(false);
  setProjectPagesOn(next);
  setState({ pagesOn: next }, DIRTY.CHROME | DIRTY.LAYOUT | DIRTY.COMMENTS);
}

function toggleHistorySidebar() {
  const next = !state.historyOpen;
  setState({ historyOpen: next }, DIRTY.CHROME | (state.pagesOn ? DIRTY.ZOOM_ONLY : DIRTY.LAYOUT));
  saveGlobalPrefs();
}

function toggleCommentsSidebar() {
  const next = !state.commentsOpen;
  setState({ commentsOpen: next }, DIRTY.CHROME | (state.pagesOn ? DIRTY.ZOOM_ONLY : DIRTY.LAYOUT));
  saveGlobalPrefs();
}

function renderChrome() {
  document.body.classList.toggle("__show_page_breaks", state.pagesOn);
  document.body.classList.toggle("__history_collapsed", !state.historyOpen);
  document.body.classList.toggle("__comments_collapsed", !state.commentsOpen);

  const pagesBtn = document.getElementById("__page_breaks_btn");
  if (pagesBtn) {
    pagesBtn.textContent = state.pagesOn ? "Pages: On" : "Pages: Off";
    pagesBtn.classList.toggle("active", state.pagesOn);
    pagesBtn.setAttribute("aria-pressed", state.pagesOn ? "true" : "false");
  }

  const zoomLabel = document.getElementById("__zoom_label");
  if (zoomLabel) {
    const pct = state.activeTab === "work" ? state.draftZoom : state.materialZoom;
    zoomLabel.textContent = `${pct}%`;
  }

  const gitBtn = document.getElementById("__export_git_btn");
  if (gitBtn) {
    gitBtn.disabled = !state.gitEnabled;
  }

  renderProjectBar();
  renderMaterialTabs();
  renderHistory();
  syncPageSettingsUi();
}

function digitFromKeyEvent(e) {
  const code = e.code || "";
  const m = code.match(/^Digit([0-9])$/);
  if (m) return Number(m[1]);
  if (/^[0-9]$/.test(e.key || "")) return Number(e.key);
  return -1;
}

function handleGlobalKeydown(e) {
  const mod = Boolean(e.ctrlKey || e.metaKey);
  const k = (e.key || "").toLowerCase();
  const code = e.code || "";
  const prevent = () => {
    if (typeof e.preventDefault === "function") e.preventDefault();
    if (typeof e.stopPropagation === "function") e.stopPropagation();
  };

  // Spotlight search always works (even from inside inputs or iframes)
  if ((mod && (k === "k" || code === "KeyK")) || (e.ctrlKey && code === "Space")) {
    prevent();
    openSpotlight("commands");
    return;
  }

  // Respect non-spotlight open modals and editable text inputs for other shortcuts
  const spotlightDlg = document.getElementById("__spotlight_dialog");
  const inSpotlight = Boolean(spotlightDlg && spotlightDlg.open);
  const otherModalOpen = Boolean(document.querySelector("dialog[open]:not(#__spotlight_dialog)"));
  if (otherModalOpen) return;

  const editable = !inSpotlight && isEditableTarget(e.target);

  if (e.altKey && !mod) {
    if (e.shiftKey) {
      // Flip between Assignments (projects) in multi-project mode
      if (e.key === "ArrowRight" || code === "ArrowRight" || code === "BracketRight" || e.key === "}") {
        if (stepProject(1)) prevent();
        return;
      }
      if (e.key === "ArrowLeft" || code === "ArrowLeft" || code === "BracketLeft" || e.key === "{") {
        if (stepProject(-1)) prevent();
        return;
      }
      const digit = digitFromKeyEvent(e);
      if (digit >= 1 && digit <= 9) {
        if (selectProjectByIndex(digit - 1)) prevent();
        return;
      }
      // View, layout, and export actions
      if (k === "b" || code === "KeyB") { prevent(); closeSpotlight(); togglePagesMode(); return; }
      if (k === "h" || code === "KeyH") { prevent(); closeSpotlight(); toggleHistorySidebar(); return; }
      if (k === "c" || code === "KeyC") { prevent(); closeSpotlight(); toggleCommentsSidebar(); return; }
      if (k === "t" || code === "KeyT") { prevent(); closeSpotlight(); cycleTheme(); return; }
      if (k === "d" || code === "KeyD") { prevent(); closeSpotlight(); toggleSpreadMode(); return; }
      if (k === "p" || code === "KeyP") { prevent(); closeSpotlight(); triggerPdfExport(); return; }
      if (k === "m" || code === "KeyM") { prevent(); closeSpotlight(); triggerMarkdownExport(); return; }
      if (k === "g" || code === "KeyG") { prevent(); closeSpotlight(); triggerGitExport(); return; }
      return;
    }

    // Alt (no Shift): jump to destinations, shortcuts, or flip between Files (resource tabs)
    if (k === "j" || code === "KeyJ") {
      prevent();
      openSpotlight("destinations");
      return;
    }
    if (k === "/" || code === "Slash") {
      prevent();
      closeSpotlight();
      openShortcutsDialog();
      return;
    }
    if (e.key === "ArrowRight" || code === "ArrowRight" || code === "BracketRight" || e.key === "]") {
      if (stepFileTab(1)) {
        prevent();
        closeSpotlight();
      }
      return;
    }
    if (e.key === "ArrowLeft" || code === "ArrowLeft" || code === "BracketLeft" || e.key === "[") {
      if (stepFileTab(-1)) {
        prevent();
        closeSpotlight();
      }
      return;
    }
    if (e.key === "ArrowDown" || code === "ArrowDown") {
      if (state.activeTab === "work" && state.diffHunks && state.diffHunks.length > 0) {
        prevent();
        stepDiffHunk(1);
      }
      return;
    }
    if (e.key === "ArrowUp" || code === "ArrowUp") {
      if (state.activeTab === "work" && state.diffHunks && state.diffHunks.length > 0) {
        prevent();
        stepDiffHunk(-1);
      }
      return;
    }
    const digit = digitFromKeyEvent(e);
    if (digit >= 0) {
      const idx = digit === 0 ? 9 : digit - 1;
      if (selectFileTabByIndex(idx)) {
        prevent();
        closeSpotlight();
      }
      return;
    }
    return;
  }

  if (editable || inSpotlight) return;

  // Bare single-hand navigation shortcuts (when not typing in an input or modal)
  if (!mod && !e.altKey) {
    if (e.key === "?") {
      prevent();
      openShortcutsDialog();
      return;
    }
    if (e.key === "/" && !e.shiftKey) {
      prevent();
      openSpotlight("destinations");
      return;
    }
    if (e.key === "]" && !e.shiftKey) {
      if (stepFileTab(1)) prevent();
      return;
    }
    if (e.key === "[" && !e.shiftKey) {
      if (stepFileTab(-1)) prevent();
      return;
    }
    if (e.key === "}" || (e.shiftKey && code === "BracketRight")) {
      if (stepProject(1)) prevent();
      return;
    }
    if (e.key === "{" || (e.shiftKey && code === "BracketLeft")) {
      if (stepProject(-1)) prevent();
      return;
    }
    const digit = digitFromKeyEvent(e);
    if (digit >= 0) {
      if (e.shiftKey) {
        if (digit >= 1 && digit <= 9 && selectProjectByIndex(digit - 1)) prevent();
      } else {
        const idx = digit === 0 ? 9 : digit - 1;
        if (selectFileTabByIndex(idx)) prevent();
      }
      return;
    }
  }
  if (mod && (k === "p" || code === "KeyP")) {
    if (state.activeTab === "work") {
      prevent();
      printCleanDraft();
    }
    return;
  }
  if (mod && (e.key === "=" || e.key === "+" || code === "Equal")) {
    prevent();
    stepActiveZoom(10);
    return;
  }
  if (mod && (e.key === "-" || code === "Minus")) {
    prevent();
    stepActiveZoom(-10);
    return;
  }
  if (mod && (e.key === "0" || code === "Digit0")) {
    prevent();
    resetActiveZoom();
    return;
  }
  if (e.key === "Escape") {
    const panel = document.getElementById("__page_settings_panel");
    if (panel && panel.classList.contains("open")) {
      setPageSettingsOpen(false);
    }
    hideProjectPreview();
  }
}

function initShellButtons() {
  const themeBtn = document.getElementById("__mat_dark_btn");
  if (themeBtn) themeBtn.addEventListener("click", cycleTheme);

  const pagesBtn = document.getElementById("__page_breaks_btn");
  if (pagesBtn) pagesBtn.addEventListener("click", togglePagesMode);

  const histClose = document.getElementById("__toggle_history_btn");
  const histOpen = document.getElementById("__reopen_history_btn");
  if (histClose) histClose.addEventListener("click", toggleHistorySidebar);
  if (histOpen) histOpen.addEventListener("click", toggleHistorySidebar);

  const commClose = document.getElementById("__toggle_comments_btn");
  const commOpen = document.getElementById("__reopen_comments_btn");
  if (commClose) commClose.addEventListener("click", toggleCommentsSidebar);
  if (commOpen) commOpen.addEventListener("click", toggleCommentsSidebar);

  document.querySelectorAll("#__zoom_controls [data-zoom]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const action = btn.dataset.zoom;
      if (action === "in") stepActiveZoom(10);
      else if (action === "out") stepActiveZoom(-10);
      else if (action === "reset") resetActiveZoom();
    });
  });

  const pdfBtn = document.getElementById("__export_pdf_btn");
  if (pdfBtn) pdfBtn.addEventListener("click", triggerPdfExport);

  const gitBtn = document.getElementById("__export_git_btn");
  if (gitBtn) gitBtn.addEventListener("click", triggerGitExport);

  window.addEventListener("popstate", () => {
    const nextBase = detectApiBase();
    if (state.multiProject && nextBase && nextBase !== state.apiBase) {
      const m = nextBase.match(/^\/p\/([^/]+)$/);
      if (m) {
        const pid = decodeURIComponent(m[1]);
        const params = new URLSearchParams(window.location.search);
        const tabParam = params.get("tab");
        const revParam = params.get("rev");
        switchProject(pid, { tab: tabParam || "work", rev: revParam || null, pushHistory: false });
      }
    }
  });

  window.addEventListener("keydown", handleGlobalKeydown, true);
  window.addEventListener("message", (ev) => {
    if (ev.origin !== window.location.origin) return;
    if (ev.data && ev.data.type === "live-doc-shortcut") {
      handleGlobalKeydown(ev.data);
    }
  });

  try {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    if (mq && typeof mq.addEventListener === "function") {
      mq.addEventListener("change", () => {
        if (state.themeMode === "device") {
          scheduleRender(DIRTY.THEME);
        }
      });
    }
  } catch {
    // matchMedia unavailable
  }
}

/* ---------------- Surgical SSE Reconciliation ---------------- */

async function refreshApiState(dirtyAfter) {
  try {
    const res = await fetch(`${state.apiBase}/__api/state`, { cache: "no-store" });
    if (res.status === 404) {
      window.location.replace("/");
      return;
    }
    if (!res.ok) return;
    const data = await res.json();
    state.projects = Array.isArray(data.projects) ? data.projects : [];
    state.multiProject = Boolean(data.multiProject);
    state.gitEnabled = Boolean(data.gitEnabled);
    state.history = Array.isArray(data.history) ? data.history : [];
    state.materials = Array.isArray(data.materials) ? data.materials : [];
    if (state.activeTab !== "work" && !state.materials.some((m) => m.id === state.activeTab)) {
      state.activeTab = "work";
    }
    if (data.versions) {
      state.appliedVersions.materials = data.versions.materials;
    }
    scheduleRender(dirtyAfter);
  } catch {
    // Next SSE tick will retry
  }
}

function connectEvents() {
  if (eventSource) {
    eventSource.close();
  }
  eventSource = new EventSource(`${state.apiBase}/__events`);

  eventSource.addEventListener("project-removed", (ev) => {
    try {
      const payload = JSON.parse(ev.data || "{}");
      window.location.replace(payload.url || "/");
    } catch {
      window.location.replace("/");
    }
  });

  eventSource.onmessage = (ev) => {
    let snap;
    try {
      snap = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (!snap || typeof snap !== "object") return;

    // Boot or UI shell asset change requires a full reload.
    if (
      (state.seenVersions.boot && snap.boot && snap.boot !== state.seenVersions.boot) ||
      (state.seenVersions.shell && snap.shell && snap.shell !== state.seenVersions.shell)
    ) {
      window.location.reload();
      return;
    }

    if (snap.projects && snap.projects !== state.seenVersions.projects) {
      state.seenVersions.projects = snap.projects;
      refreshApiState(DIRTY.CHROME);
    }

    if (typeof snap.doc === "number" && snap.doc > state.seenVersions.doc) {
      state.seenVersions.doc = snap.doc;
      refreshApiState(DIRTY.DOC | DIRTY.CHROME);
    }

    if (typeof snap.comments === "number" && snap.comments > state.appliedVersions.comments) {
      state.seenVersions.comments = snap.comments;
      fetchCommentsIfNewer();
    }

    if (typeof snap.materials === "number" && snap.materials > state.appliedVersions.materials) {
      state.seenVersions.materials = snap.materials;
      refreshApiState(DIRTY.CHROME | DIRTY.MATERIALS);
    }
  };
}

/* ---------------- Strict Linear Boot ---------------- */

async function boot() {
  state.apiBase = detectApiBase();

  const res = await fetch(`${state.apiBase}/__api/state`, { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Failed to hydrate /__api/state (HTTP ${res.status})`);
  }
  const data = await res.json();

  state.multiProject = Boolean(data.multiProject);
  state.gitEnabled = Boolean(data.gitEnabled);
  state.projects = Array.isArray(data.projects) ? data.projects : [];
  state.project = data.project || { id: "", title: "Document", apiBase: state.apiBase, pageUrl: "/" };
  state.author = data.author || "Author";
  state.printConfig = data.printConfig;
  state.history = Array.isArray(data.history) ? data.history : [];
  state.comments = Array.isArray(data.comments) ? data.comments : [];
  state.materials = Array.isArray(data.materials) ? data.materials : [];

  const v = data.versions || {};
  state.seenVersions = {
    boot: v.boot || "",
    shell: v.shell || "",
    projects: v.projects || "",
    doc: Number(v.doc) || 1,
    comments: Number(v.comments) || 1,
    materials: Number(v.materials) || 1,
  };
  state.appliedVersions = {
    doc: state.seenVersions.doc,
    comments: state.seenVersions.comments,
    materials: state.seenVersions.materials,
  };

  if (state.project && state.project.title) {
    document.title = `${state.project.title} - Live Preview`;
  }

  // Merge validated global preferences
  const prefs = loadGlobalPrefs(state.printConfig);
  state.draftZoom = prefs.draftZoom;
  state.materialZoom = prefs.materialZoom;
  state.pagesOnByProject = prefs.pagesOnByProject;
  state.pagesOn = getProjectPagesOn();
  state.themeMode = prefs.themeMode;
  state.resolvedTheme = computeResolvedTheme(state.themeMode);
  state.historyOpen = prefs.historyOpen;
  state.commentsOpen = prefs.commentsOpen;
  state.printPrefs = prefs.printPrefs;

  // Merge project-scoped session state and URL query overrides
  const sess = loadProjectSession();
  const params = new URLSearchParams(window.location.search);
  const revParam = (params.get("rev") || "").trim();
  const tabParam = (params.get("tab") || "").trim();

  if (revParam === "clean") {
    state.revision = "clean";
    state.viewMode = "clean";
  } else if (revParam) {
    state.revision = revParam;
    state.viewMode = "diff";
  } else {
    state.revision = "latest";
    state.viewMode = "diff";
  }

  const desiredTab = tabParam || sess.activeTab || "work";
  state.activeTab =
    desiredTab === "work" || state.materials.some((m) => m.id === desiredTab) ? desiredTab : "work";

  if (sess.commentFilter === "open" || sess.commentFilter === "resolved" || sess.commentFilter === "all") {
    state.commentFilter = sess.commentFilter;
  }
  state.spreadMode = Boolean(sess.spreadMode);

  // Register renderers and inter-module hooks (strict acyclic flow)
  registerRenderer("theme", renderTheme);
  registerRenderer("chrome", renderChrome);
  registerRenderer("doc", loadDraft);
  registerRenderer("layout", layoutDraft);
  registerRenderer("zoomOnly", zoomOnlyDraft);
  registerRenderer("comments", renderComments);
  registerRenderer("materials", renderMaterials);

  registerToastFn(showToast);
  registerDocumentHooks({
    onSelectionChange: handleSelectionUpdate,
    onDraftClick: handleDraftClickForComment,
    onShortcutKey: handleGlobalKeydown,
    onSheetsUpdated: refreshHighlights,
    onDiffFocusChanged: updateDiffNavLabel,
  });
  registerMaterialHooks({
    onShortcutKey: handleGlobalKeydown,
  });

  // Bind all shell UI listeners
  initTooltips();
  initDialogDismiss();
  initShellButtons();
  initPageSettingsUi();
  initProjectPreviewBar();
  initSpotlightUi();
  initCommentsUi();
  initHistoryUi();
  initMaterialsUi();

  const docScroll = document.getElementById("__doc_scroll");
  initDraftResizeObserver(docScroll);

  // Expose read-only test surface and open SSE
  state.booted = true;
  exposeTestSurface();
  connectEvents();

  // Trigger first coalesced rAF render
  scheduleRender(DIRTY.THEME | DIRTY.CHROME | DIRTY.DOC | DIRTY.COMMENTS | DIRTY.MATERIALS);
}

boot().catch((err) => {
  console.error("Live Doc Server boot error:", err);
  showToast("Failed to initialize preview", "danger");
});
