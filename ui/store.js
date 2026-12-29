/**
 * Single state store, coalesced rAF scheduler, persistence, and read-only window.__ld surface.
 */

import { computePageSlices, mapDocYToSheetY, sheetYToDocY } from "./pagination.js";

export const DIRTY = {
  THEME: 1 << 0,
  CHROME: 1 << 1,
  DOC: 1 << 2,
  LAYOUT: 1 << 3,
  COMMENTS: 1 << 4,
  ZOOM_ONLY: 1 << 5,
  MATERIALS: 1 << 6,
};

export const PREFS_KEY = "live_doc_prefs_v2";
const LEGACY_THEME_KEY = "live_mat_dark";

function makeInstanceId() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `inst-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export const INSTANCE_ID = makeInstanceId();

export const state = {
  booted: false,
  apiBase: "",
  multiProject: false,
  gitEnabled: true,
  projects: [],
  project: null,
  author: "Author",
  printConfig: null,
  seenVersions: { boot: "", shell: "", doc: 0, comments: 0, materials: 0, projects: "" },
  appliedVersions: { doc: 0, comments: 0, materials: 0 },

  // Navigation & view mode
  activeTab: "work",
  revision: "latest",
  viewMode: "diff",
  pagesOn: false,
  pagesOnByProject: {},
  draftZoom: 100,
  materialZoom: 100,
  themeMode: "device",
  resolvedTheme: "light",
  historyOpen: true,
  commentsOpen: true,
  commentFilter: "open",
  activeCommentId: null,
  activeDiffIdx: 0,
  spreadMode: false,

  // Data
  printPrefs: { paper: "letter", font: "default", size: null, line: null, margin: 1.0 },
  history: [],
  comments: [],
  materials: [],
  notifications: [],
  diffHunks: [],

  // Derived runtime state (never persisted)
  textIndex: null,
  slices: [],
  sheetTops: [],
  effectiveScale: 1.0,
  unscaledW: 816,
  unscaledH: 1056,
  loadedDocKey: "",
  loadedSnapshotId: "",
  docLoadId: 0,
  renderSeq: 0,
};

let pendingDirty = 0;
let rafId = 0;
let loadingDocId = null;
const renderers = {
  theme: null,
  chrome: null,
  doc: null,
  layout: null,
  comments: null,
  zoomOnly: null,
  materials: null,
};

export function registerRenderer(name, fn) {
  if (Object.prototype.hasOwnProperty.call(renderers, name)) {
    renderers[name] = fn;
  }
}

export function setLoadingDocId(id) {
  loadingDocId = id;
}

export function getLoadingDocId() {
  return loadingDocId;
}

export function isReady() {
  return state.booted && pendingDirty === 0 && loadingDocId === null;
}

export function clampZoom(val) {
  const n = Math.round(Number(val));
  if (!Number.isFinite(n)) return 100;
  return Math.max(50, Math.min(200, n));
}

export function normalizePrintPrefsClient(raw, printConfig) {
  const cfg = printConfig || state.printConfig || {
    papers: { letter: {}, a4: {} },
    fonts: { default: {} },
    uiLimits: {
      size: { min: 8.5, max: 15.0, step: 0.5 },
      line: { min: 1.0, max: 2.2, step: 0.05 },
      margin: { min: 0.4, max: 1.5, step: 0.05 },
    },
    defaults: { paper: "letter", font: "default", size: null, line: null, margin: 1.0 },
  };
  const d = cfg.defaults;
  if (!raw || typeof raw !== "object") return { ...d };
  const lim = cfg.uiLimits;
  const paper = typeof raw.paper === "string" && Object.prototype.hasOwnProperty.call(cfg.papers, raw.paper)
    ? raw.paper
    : d.paper;
  const font = typeof raw.font === "string" && Object.prototype.hasOwnProperty.call(cfg.fonts, raw.font)
    ? raw.font
    : d.font;

  function parseOpt(v, lo, hi, fallback) {
    if (v === null || v === undefined || v === "") return fallback;
    const n = Number(v);
    if (!Number.isFinite(n)) return fallback;
    return Math.max(lo, Math.min(hi, n));
  }

  return {
    paper,
    font,
    size: parseOpt(raw.size, lim.size.min, lim.size.max, null),
    line: parseOpt(raw.line, lim.line.min, lim.line.max, null),
    margin: parseOpt(raw.margin, lim.margin.min, lim.margin.max, d.margin),
  };
}

export function computeResolvedTheme(mode) {
  if (mode === "dark") return "dark";
  if (mode === "light") return "light";
  try {
    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
      return "dark";
    }
  } catch {
    // matchMedia unavailable
  }
  return "light";
}

export function loadGlobalPrefs(printConfig) {
  let raw = null;
  try {
    const s = localStorage.getItem(PREFS_KEY);
    if (s) raw = JSON.parse(s);
  } catch {
    raw = null;
  }
  const obj = raw && typeof raw === "object" ? raw : {};
  let themeMode = obj.themeMode;
  if (themeMode !== "light" && themeMode !== "dark" && themeMode !== "device") {
    try {
      const legacy = localStorage.getItem(LEGACY_THEME_KEY);
      if (legacy === "light" || legacy === "dark" || legacy === "device") {
        themeMode = legacy;
      } else if (legacy === "1") {
        themeMode = "dark";
      } else if (legacy === "0") {
        themeMode = "light";
      } else {
        themeMode = "device";
      }
    } catch {
      themeMode = "device";
    }
  }
  const rawPagesMap = obj.pagesOnByProject && typeof obj.pagesOnByProject === "object"
    ? obj.pagesOnByProject
    : {};
  const pagesOnByProject = {};
  for (const [k, v] of Object.entries(rawPagesMap)) {
    if (typeof k === "string" && k) pagesOnByProject[k] = Boolean(v);
  }
  return {
    draftZoom: clampZoom(obj.draftZoom ?? 100),
    materialZoom: clampZoom(obj.materialZoom ?? 100),
    pagesOnByProject,
    themeMode,
    historyOpen: obj.historyOpen !== false,
    commentsOpen: obj.commentsOpen !== false,
    printPrefs: normalizePrintPrefsClient(obj.printPrefs, printConfig),
  };
}

export function getProjectPagesOn(projectId = null) {
  const pid = projectId || (state.project && state.project.id) || "default";
  return Boolean(state.pagesOnByProject && state.pagesOnByProject[pid]);
}

export function setProjectPagesOn(next, projectId = null) {
  const pid = projectId || (state.project && state.project.id) || "default";
  if (!state.pagesOnByProject || typeof state.pagesOnByProject !== "object") {
    state.pagesOnByProject = {};
  }
  state.pagesOnByProject[pid] = Boolean(next);
  saveGlobalPrefs();
}

export function saveGlobalPrefs() {
  const payload = {
    draftZoom: state.draftZoom,
    materialZoom: state.materialZoom,
    pagesOnByProject: state.pagesOnByProject || {},
    themeMode: state.themeMode,
    historyOpen: state.historyOpen,
    commentsOpen: state.commentsOpen,
    printPrefs: state.printPrefs,
  };
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(payload));
  } catch {
    // Storage quota or restricted mode
  }
}

function projectSessionKey() {
  const pid = (state.project && state.project.id) || "default";
  return `live_doc_proj_${pid}`;
}

export function loadProjectSession() {
  try {
    const raw = sessionStorage.getItem(projectSessionKey());
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

export function saveProjectSession(extra = {}) {
  const prev = loadProjectSession();
  const next = {
    ...prev,
    activeTab: state.activeTab,
    commentFilter: state.commentFilter,
    spreadMode: state.spreadMode,
    ...extra,
  };
  try {
    sessionStorage.setItem(projectSessionKey(), JSON.stringify(next));
  } catch {
    // Ignore session storage errors
  }
}

export function setState(patch, dirtyMask = 0) {
  if (patch && typeof patch === "object") {
    Object.assign(state, patch);
  }
  if (dirtyMask) {
    scheduleRender(dirtyMask);
  }
}

export function scheduleRender(dirtyMask) {
  pendingDirty |= dirtyMask;
  if (!rafId) {
    rafId = requestAnimationFrame(flushRender);
  }
}

export function flushRenderNow() {
  if (rafId) {
    cancelAnimationFrame(rafId);
    rafId = 0;
  }
  flushRender();
}

function flushRender() {
  rafId = 0;
  const dirty = pendingDirty;
  pendingDirty = 0;
  if (!dirty) return;

  if ((dirty & DIRTY.THEME) && renderers.theme) {
    renderers.theme();
  }
  if ((dirty & DIRTY.MATERIALS) && renderers.materials) {
    renderers.materials();
  }
  if ((dirty & DIRTY.CHROME) && renderers.chrome) {
    renderers.chrome();
  }
  if ((dirty & DIRTY.DOC) && renderers.doc) {
    renderers.doc();
  }

  // Strictly skip LAYOUT and ZOOM_ONLY while a draft iframe load is in flight.
  if (loadingDocId === null) {
    if ((dirty & DIRTY.LAYOUT) && renderers.layout) {
      renderers.layout();
    } else if ((dirty & DIRTY.ZOOM_ONLY) && renderers.zoomOnly) {
      renderers.zoomOnly();
    }
  }

  if ((dirty & DIRTY.COMMENTS) && renderers.comments) {
    renderers.comments();
  }

  state.renderSeq += 1;
}

export function getDocLoadKey() {
  return `${state.revision}|${state.viewMode}|${state.seenVersions.doc}`;
}

export function exposeTestSurface() {
  window.__ldInstanceId = INSTANCE_ID;
  window.__ld = {
    get ready() {
      return isReady();
    },
    get seq() {
      return state.renderSeq;
    },
    get instanceId() {
      return INSTANCE_ID;
    },
    snapshot() {
      const snap = {
        activeTab: state.activeTab,
        revision: state.revision,
        viewMode: state.viewMode,
        pagesOn: state.pagesOn,
        draftZoom: state.draftZoom,
        materialZoom: state.materialZoom,
        themeMode: state.themeMode,
        resolvedTheme: state.resolvedTheme,
        spreadMode: state.spreadMode,
        effectiveScale: state.effectiveScale,
        unscaledW: state.unscaledW,
        unscaledH: state.unscaledH,
        sliceCount: state.slices.length,
        slices: state.slices.map((s) => ({ startY: s.startY, endY: s.endY })),
        sheetTops: state.sheetTops.slice(),
        loadedSnapshotId: state.loadedSnapshotId,
        renderSeq: state.renderSeq,
        versions: { ...state.appliedVersions },
      };
      return typeof structuredClone === "function" ? structuredClone(snap) : JSON.parse(JSON.stringify(snap));
    },
    getDraftDoc() {
      const frame = document.getElementById("__draft_frame");
      return frame ? frame.contentDocument : null;
    },
    computePageSlices,
    mapDocYToSheetY,
    sheetYToDocY,
  };
}
