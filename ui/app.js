/**
 * Deterministic application boot, /__api/state hydration, SSE reconciliation,
 * shell controls (comboboxes, sliders, spotlight, shortcuts, tooltips, toasts, project bar),
 * and keyboard shortcuts.
 */

import {
  DIRTY,
  computeResolvedTheme,
  exposeTestSurface,
  loadGlobalPrefs,
  loadProjectSession,
  normalizePrintPrefsClient,
  registerRenderer,
  saveGlobalPrefs,
  saveProjectSession,
  scheduleRender,
  setState,
  state,
} from "./store.js";
import {
  initDraftResizeObserver,
  resetActiveZoom,
  stepActiveZoom,
} from "./zoom.js";
import {
  layoutDraft,
  loadDraft,
  printCleanDraft,
  registerDocumentHooks,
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
import { initHistoryUi, renderHistory, selectRevision, stepDiffHunk } from "./history.js";
import {
  getActiveMaterialKind,
  initMaterialsUi,
  renderMaterialTabs,
  renderMaterials,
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
  list.appendChild(workA);

  (proj.materials || []).forEach((m) => {
    const a = document.createElement("a");
    a.className = "preview-tab";
    a.href = `${proj.url}?tab=${encodeURIComponent(m.id)}`;
    a.textContent = m.title;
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
      if (!isCurrent) window.location.href = proj.url;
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
  });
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
    label: "My Work",
    keywords: "work draft document tab",
    run: () => switchTab("work"),
  });
  (state.materials || []).forEach((m) => {
    dests.push({
      label: m.title,
      keywords: `material tab ${m.title} ${m.file}`,
      run: () => switchTab(m.id),
    });
  });
  (state.projects || []).forEach((p) => {
    if (state.project && p.id === state.project.id) return;
    dests.push({
      label: `Project: ${p.title}`,
      keywords: `project ${p.title} ${p.id}`,
      run: () => {
        window.location.href = p.url;
      },
    });
  });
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
    keywords: "export download markdown md",
    run: () => triggerMarkdownExport(),
  });
  cmds.push({
    label: "Export as PDF",
    keywords: "export download pdf",
    run: () => triggerPdfExport(),
  });
  if (state.gitEnabled) {
    cmds.push({
      label: "Export Git history (.zip)",
      keywords: "export download git zip history",
      run: () => triggerGitExport(),
    });
  }

  cmds.push({
    label: "Cycle theme (Light / Dark / Device)",
    keywords: "theme dark light device mode",
    run: () => cycleTheme(),
  });

  cmds.push({
    label: state.pagesOn ? "Disable Pages preview (Pages: Off)" : "Enable Pages preview (Pages: On)",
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
    keywords: "history sidebar panel",
    run: () => toggleHistorySidebar(),
  });

  cmds.push({
    label: state.commentsOpen ? "Hide Comments sidebar" : "Show Comments sidebar",
    keywords: "comments sidebar panel",
    run: () => toggleCommentsSidebar(),
  });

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
  switchSpotlightMode(mode);
  if (!dlg.open) dlg.showModal();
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
  { label: "Print clean document", keys: ["Ctrl", "P"] },
  { label: "Submit comment or reply", keys: ["Ctrl", "Enter"] },
  { label: "Zoom in", keys: ["Ctrl", "+"] },
  { label: "Zoom out", keys: ["Ctrl", "-"] },
  { label: "Reset zoom", keys: ["Ctrl", "0"] },
  { label: "Keyboard shortcuts", keys: ["?"] },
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
  setState({ pagesOn: next }, DIRTY.CHROME | DIRTY.LAYOUT | DIRTY.COMMENTS);
  saveGlobalPrefs();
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

function handleGlobalKeydown(e) {
  const mod = e.ctrlKey || e.metaKey;

  if (mod && e.key.toLowerCase() === "k") {
    e.preventDefault();
    openSpotlight();
    return;
  }
  if (e.ctrlKey && e.code === "Space") {
    e.preventDefault();
    openSpotlight();
    return;
  }
  if (e.altKey && e.key.toLowerCase() === "j") {
    e.preventDefault();
    openSpotlight("destinations");
    return;
  }
  if (e.altKey && e.key === "/") {
    e.preventDefault();
    openShortcutsDialog();
    return;
  }
  if (!mod && !e.altKey && e.key === "?" && !isEditableTarget(e.target)) {
    e.preventDefault();
    openShortcutsDialog();
    return;
  }
  if (mod && e.key.toLowerCase() === "p") {
    if (state.activeTab === "work") {
      e.preventDefault();
      printCleanDraft();
    }
    return;
  }
  if (mod && (e.key === "=" || e.key === "+")) {
    e.preventDefault();
    stepActiveZoom(10);
    return;
  }
  if (mod && e.key === "-") {
    e.preventDefault();
    stepActiveZoom(-10);
    return;
  }
  if (mod && e.key === "0") {
    e.preventDefault();
    resetActiveZoom();
    return;
  }
  if (e.key === "Escape") {
    const panel = document.getElementById("__page_settings_panel");
    if (panel && panel.classList.contains("open")) {
      setPageSettingsOpen(false);
    }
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

  document.addEventListener("keydown", handleGlobalKeydown);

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
  state.pagesOn = prefs.pagesOn;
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
