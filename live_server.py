#!/usr/bin/env python3
"""Reusable live-reload server with SSE instant refresh, edit-history diff sidebar, and interactive comments.

Usage:
    python3 live_server.py ./example
    PORT=8765 python3 live_server.py /path/to/your-draft --author "Your Name"
"""

import argparse
import difflib
import html
import http.server
import json
import mimetypes
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SCRIPT_PATH = Path(__file__).resolve()
SCRIPT_MTIME = SCRIPT_PATH.stat().st_mtime_ns
BOOT_ID = uuid.uuid4().hex[:8]
TARGET_DIR = BASE_DIR / "example"
TARGET_FILE = TARGET_DIR / "index.html"
COMMENTS_FILE = TARGET_DIR / "comments.json"
GIT_ENABLED = False
PORT = int(os.environ.get("PORT", "8765"))
DEFAULT_AUTHOR = os.environ.get("LIVE_DOC_AUTHOR", "Author")

LOCK = threading.Lock()
COND = threading.Condition(LOCK)
HTTPD = None
RESTART_EVENT = threading.Event()
PROJECTS_CONFIG_FILE: Path | None = None
PROJECTS_CONFIG_MTIME: int = 0
PROJECTS_CONFIG_VER: int = 0
MULTI_PROJECT_MODE: bool = False
PROJECTS: list = []
PROJECTS_BY_ID: dict = {}

SITE_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<style>'
    'rect{fill:#172027}g{stroke:#f3f6f5}'
    '@media(prefers-color-scheme:dark){rect{fill:#151d21;stroke:#3a4a51;stroke-width:1.5}g{stroke:#62c8d8}}'
    '</style>'
    '<rect x="1" y="1" width="30" height="30" rx="7"/>'
    '<g transform="translate(6 6) scale(0.8333)" fill="none" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M13 21h8"/>'
    '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/>'
    '</g></svg>'
)

LUCIDE_TAB_ICONS = {
    "file-text",
    "pen-line",
    "folder",
    "book-open",
    "calendar",
    "clipboard-check",
    "scissors",
    "presentation",
    "message-square-text",
    "scroll-text",
    "layers",
    "file-code",
    "video",
    "list-checks",
    "mail",
}


def pick_tab_icon(title: str, tab_id: str, filename: str, explicit_icon: str | None = None, default_icon: str = "file-text") -> str:
    if explicit_icon:
        cleaned = str(explicit_icon).strip().lower()
        if cleaned in LUCIDE_TAB_ICONS:
            return cleaned
    hay = f"{title} {tab_id} {filename}".lower()
    if any(k in hay for k in ("rubric", "checklist", "criteria", "grade")):
        return "clipboard-check"
    if any(k in hay for k in ("schedule", "calendar", "timeline", "deadline")):
        return "calendar"
    if any(k in hay for k in ("feedback", "comment", "review", "note")):
        return "message-square-text"
    if any(k in hay for k in ("transcript", "video", "talk", "bts", "film", "recording")):
        return "video"
    if any(k in hay for k in ("slide", "deck", "lecture", "presentation")):
        return "presentation"
    if any(k in hay for k in ("abridg", "cut", "edit")):
        return "scissors"
    if any(k in hay for k in ("email", "mail", "participation")):
        return "mail"
    if any(k in hay for k in ("syllabus", "book", "folger", "reading", "play", "chapter")):
        return "book-open"
    if any(k in hay for k in ("script", "prose", "essay", "paper", "draft", "sample")):
        return "scroll-text"
    if filename.lower().endswith((".html", ".htm")) and "transcript" not in hay:
        return "file-code"
    return default_icon

UI_INJECT_TEMPLATE = r"""
<style id="__live_ui_css">
  @import url("https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans:wght@400;500;600;700&display=swap");

  :root,
  html[data-theme="light"] {
    color-scheme: light;
    --__dg-canvas: #ecefec;
    --__dg-surface: #f7f8f5;
    --__dg-surface-raised: #ffffff;
    --__dg-ink: #172027;
    --__dg-ink-strong: #0a0d0f;
    --__dg-muted: #536168;
    --__dg-faint: #778287;
    --__dg-line: #c8d1d0;
    --__dg-line-strong: #9dacab;
    --__dg-action-primary: #d5dcdb;
    --__dg-action-primary-hover: #c5cfce;
    --__dg-control-selected: #596970;
    --__dg-control-selected-hover: #4b5c64;
    --__dg-focus: #005fcc;
    --__dg-accent: #006f7c;
    --__dg-accent-soft: rgba(0, 111, 124, 0.10);
    --__dg-good: #1d6846;
    --__dg-good-soft: rgba(29, 104, 70, 0.12);
    --__dg-caution: #805600;
    --__dg-caution-soft: rgba(128, 86, 0, 0.12);
    --__dg-danger: #9a332f;
    --__dg-danger-soft: rgba(154, 51, 47, 0.12);
    --__dg-derived: #63559b;
    --__dg-derived-soft: rgba(99, 85, 155, 0.12);
    --__dg-ui: "IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    --__dg-mono: "IBM Plex Mono", Consolas, monospace;
    --__dg-radius: 6px;
    --__dg-radius-sm: 4px;
    --__dg-radius-pill: 9999px;
    --__dg-shadow-sm: 0 2px 6px rgba(23, 32, 39, 0.08);
    --__dg-shadow: 0 16px 36px rgba(23, 32, 39, 0.12);
    --__dg-backdrop: rgba(0, 0, 0, 0.65);
    --__dg-projbar-h: __PROJBAR_HEIGHT__;
    --__dg-topbar-h: 48px;
    --__dg-chrome-h: calc(var(--__dg-projbar-h) + var(--__dg-topbar-h));
  }

  html[data-theme="dark"],
  html.__mat_dark,
  body.__mat_dark {
    color-scheme: dark;
    --__dg-canvas: #080b0d;
    --__dg-surface: #11171b;
    --__dg-surface-raised: #151d21;
    --__dg-ink: #dbe3e6;
    --__dg-ink-strong: #f3f6f5;
    --__dg-muted: #849094;
    --__dg-faint: #566166;
    --__dg-line: #263137;
    --__dg-line-strong: #3a4a51;
    --__dg-action-primary: #26343a;
    --__dg-action-primary-hover: #314249;
    --__dg-control-selected: #66777e;
    --__dg-control-selected-hover: #74868d;
    --__dg-focus: #9cc8ff;
    --__dg-accent: #62c8d8;
    --__dg-accent-soft: rgba(98, 200, 216, 0.12);
    --__dg-good: #79c99e;
    --__dg-good-soft: rgba(121, 201, 158, 0.14);
    --__dg-caution: #d6ad63;
    --__dg-caution-soft: rgba(214, 173, 99, 0.14);
    --__dg-danger: #df7e78;
    --__dg-danger-soft: rgba(223, 126, 120, 0.14);
    --__dg-derived: #b9aaef;
    --__dg-derived-soft: rgba(185, 170, 239, 0.14);
    --__dg-shadow-sm: 0 2px 6px rgba(0, 0, 0, 0.25);
    --__dg-shadow: 0 16px 40px rgba(0, 0, 0, 0.42);
  }

  *, *::before, *::after {
    box-sizing: border-box;
  }

  html, body {
    overflow-x: hidden !important;
  }
  html:has(body.__zoom_overflow) {
    overflow-x: auto !important;
  }
  body.__zoom_overflow {
    overflow-x: visible !important;
    min-width: max-content !important;
  }

  body {
    background: var(--__dg-canvas) !important;
    padding-top: calc(var(--__dg-chrome-h) + 24px) !important;
    padding-left: 234px !important;
    padding-right: 382px !important;
    min-width: 0;
  }
  body.__ui_ready {
    transition: padding-left 150ms ease, padding-right 150ms ease;
  }
  body.__history_collapsed {
    padding-left: 12px !important;
  }
  body.__comments_collapsed {
    padding-right: 52px !important;
  }

  /* Shared UI chrome primitives */
  .__dg_sprite {
    position: absolute;
    width: 0;
    height: 0;
    overflow: hidden;
    pointer-events: none;
  }
  .__dg_icon {
    width: 16px;
    height: 16px;
    flex: 0 0 auto;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .__dg_icon-sm {
    width: 14px;
    height: 14px;
  }
  .__dg_icon-15 {
    width: 15px;
    height: 15px;
  }
  .__dg_icon-17 {
    width: 17px;
    height: 17px;
  }
  .__dg_icon-18 {
    width: 18px;
    height: 18px;
  }
  .__dg_sr_only {
    position: absolute;
    width: 1px;
    height: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border: 0;
  }
  .__dg_spinner {
    width: 14px;
    height: 14px;
    animation: __dg_spin 700ms linear infinite;
  }
  @keyframes __dg_spin {
    to { transform: rotate(360deg); }
  }
  .__dg_ui_scope,
  .__dg_ui_scope button,
  .__dg_ui_scope input,
  .__dg_ui_scope textarea,
  .__dg_ui_scope select {
    font-family: var(--__dg-ui);
    color: var(--__dg-ink);
  }
  .__dg_ui_scope button {
    cursor: pointer;
    font: inherit;
    color: inherit;
  }
  .__dg_ui_scope :focus-visible,
  #__project_bar :focus-visible,
  #__proj_preview_bar :focus-visible,
  #__top_tabs :focus-visible,
  #__history_sidebar :focus-visible,
  #__comments_sidebar :focus-visible,
  #__zoom_controls :focus-visible,
  #__page_breaks_controls :focus-visible,
  #__page_settings_panel :focus-visible,
  #__export_controls :focus-visible,
  #__reopen_history_btn:focus-visible,
  #__reopen_comments_btn:focus-visible,
  #__selection_comment_btn:focus-visible,
  dialog.__dg_dialog :focus-visible,
  #__dg_toast_container :focus-visible {
    outline: 2px solid var(--__dg-focus) !important;
    outline-offset: 2px !important;
  }
  .__dg_kbd {
    font-family: var(--__dg-mono);
    font-size: 11px;
    line-height: 1.2;
    padding: 2px 6px;
    border-radius: var(--__dg-radius-sm);
    background: var(--__dg-surface-raised);
    border: 1px solid var(--__dg-line-strong);
    color: var(--__dg-ink);
    box-shadow: 0 1px 0 var(--__dg-line-strong);
    display: inline-block;
  }

  /* Buttons */
  .__dg_btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    font-family: var(--__dg-ui);
    font-size: 14px;
    font-weight: 500;
    line-height: 1;
    padding: 9px 16px;
    border-radius: var(--__dg-radius);
    border: 1px solid transparent;
    background: transparent;
    color: var(--__dg-ink);
    cursor: pointer;
    white-space: nowrap;
    user-select: none;
    transition: background-color 120ms ease, color 120ms ease, opacity 120ms ease, transform 80ms ease;
  }
  .__dg_btn:active:not(:disabled):not([aria-disabled="true"]) {
    transform: scale(0.98);
  }
  .__dg_btn:disabled,
  .__dg_btn[aria-disabled="true"] {
    opacity: 0.45;
    cursor: not-allowed;
    pointer-events: none;
  }
  .__dg_btn-compact {
    font-size: 13px;
    padding: 6px 10px;
    gap: 6px;
  }
  .__dg_btn-primary {
    background: var(--__dg-action-primary);
    border-color: transparent;
    color: var(--__dg-ink-strong);
    font-weight: 600;
  }
  .__dg_btn-primary:hover:not(:disabled) {
    background: var(--__dg-action-primary-hover);
  }
  .__dg_btn-secondary {
    background: transparent;
    border-color: color-mix(in srgb, var(--__dg-line) 25%, transparent);
    color: var(--__dg-ink);
  }
  .__dg_btn-secondary:hover:not(:disabled) {
    background: var(--__dg-surface-raised);
  }
  .__dg_btn-quiet {
    background: transparent;
    border-color: transparent;
    color: var(--__dg-muted);
  }
  .__dg_btn-quiet:hover:not(:disabled) {
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink-strong);
  }
  .__dg_btn-danger {
    background: var(--__dg-danger-soft);
    border-color: transparent;
    border-radius: 0 !important;
    color: var(--__dg-danger);
  }
  .__dg_btn-danger:hover:not(:disabled) {
    background: var(--__dg-danger);
    color: #ffffff;
  }
  .__dg_icon_btn {
    width: 36px;
    height: 36px;
    padding: 0;
    border: 0;
    border-radius: var(--__dg-radius);
    background: transparent;
    color: var(--__dg-muted);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    cursor: pointer;
    box-shadow: none;
    transition: color 120ms ease, opacity 120ms ease, transform 80ms ease;
  }
  .__dg_icon_btn:hover:not(:disabled) {
    color: var(--__dg-ink-strong);
    background: transparent;
  }
  .__dg_icon_btn:active:not(:disabled) {
    transform: scale(0.98);
    background: transparent;
  }
  .__dg_icon_btn:disabled {
    opacity: 0.45;
    cursor: not-allowed;
  }

  /* Badges */
  .__dg_badge {
    display: inline-flex;
    align-items: center;
    font-family: var(--__dg-ui);
    font-size: 12px;
    font-weight: 500;
    line-height: 1.2;
    letter-spacing: 0.02em;
    padding: 3px 8px;
    border: 1px solid transparent;
    border-radius: var(--__dg-radius-pill);
    white-space: nowrap;
  }
  .__dg_badge-nominal {
    background: var(--__dg-surface-raised);
    color: var(--__dg-muted);
  }
  .__dg_badge-danger {
    background: var(--__dg-danger-soft);
    color: var(--__dg-danger);
    border-radius: 0;
  }

  /* Top Navigation Bar, Project Bar & Tabs */
  #__project_bar {
    position: fixed;
    top: 0;
    left: 0;
    right: 0;
    height: var(--__dg-projbar-h);
    background: var(--__dg-surface);
    border-bottom: 1px solid var(--__dg-line);
    z-index: 10003;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 0 16px;
    font-family: var(--__dg-ui);
    user-select: none;
  }
  .__bar_label {
    font-family: var(--__dg-mono);
    font-size: 11px;
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--__dg-muted);
    white-space: nowrap;
    flex: 0 0 auto;
    min-width: 102px;
    padding-right: 12px;
    border-right: 1px solid var(--__dg-line);
    line-height: 1;
  }
  #__proj_bar_label {
    color: var(--__dg-ink);
  }
  #__project_tablist {
    display: flex;
    align-items: stretch;
    gap: 20px;
    flex: 1 1 auto;
    min-width: 0;
    height: 100%;
    overflow-x: auto;
    overflow-y: hidden;
    scrollbar-width: none;
  }
  #__project_tablist::-webkit-scrollbar {
    display: none;
  }
  #__project_bar button.proj-tab {
    position: relative;
    display: inline-flex;
    align-items: center;
    gap: 7px;
    flex: 0 0 auto;
    height: 100%;
    background: transparent;
    color: var(--__dg-muted);
    border: 0;
    border-radius: 0;
    padding: 8px 4px;
    font-family: var(--__dg-ui);
    font-size: 13.5px;
    font-weight: 500;
    line-height: 1.2;
    cursor: pointer;
    white-space: nowrap;
    transition: color 120ms ease;
  }
  #__project_bar button.proj-tab .__dg_icon {
    color: var(--__dg-faint);
    transition: color 120ms ease;
  }
  #__project_bar button.proj-tab:hover {
    color: var(--__dg-ink-strong);
  }
  #__project_bar button.proj-tab:hover .__dg_icon,
  #__project_bar button.proj-tab[aria-selected="true"] .__dg_icon,
  #__project_bar button.proj-tab.active .__dg_icon {
    color: var(--__dg-ink-strong);
  }
  #__project_bar button.proj-tab[aria-selected="true"],
  #__project_bar button.proj-tab.active {
    color: var(--__dg-ink-strong);
    font-weight: 600;
  }
  #__project_bar button.proj-tab[aria-selected="true"]::after,
  #__project_bar button.proj-tab.active::after {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    height: 2px;
    background: var(--__dg-ink-strong);
  }

  #__top_tabs {
    position: fixed;
    top: var(--__dg-projbar-h);
    left: 0;
    right: 0;
    height: var(--__dg-topbar-h);
    background: var(--__dg-canvas);
    border-bottom: 1px solid var(--__dg-line);
    z-index: 10002;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 0 16px;
    font-family: var(--__dg-ui);
    user-select: none;
  }
  #__mobile_menu_btn {
    display: none;
    width: 44px;
    height: 44px;
    margin-left: -8px;
  }
  #__top_tablist {
    display: flex;
    align-items: stretch;
    gap: 20px;
    flex: 1 1 auto;
    min-width: 0;
    height: 100%;
    overflow-x: auto;
    overflow-y: hidden;
    scrollbar-width: none;
  }
  #__top_tablist::-webkit-scrollbar {
    display: none;
  }
  #__top_tabs button.top-tab {
    position: relative;
    display: inline-flex;
    align-items: center;
    gap: 7px;
    flex: 0 0 auto;
    height: 100%;
    background: transparent;
    color: var(--__dg-muted);
    border: 0;
    border-radius: 0;
    padding: 10px 4px;
    font-family: var(--__dg-ui);
    font-size: 14px;
    font-weight: 500;
    line-height: 1.2;
    cursor: pointer;
    white-space: nowrap;
    transition: color 120ms ease;
  }
  #__top_tabs button.top-tab .__dg_icon {
    color: var(--__dg-faint);
    transition: color 120ms ease;
  }
  #__top_tabs button.top-tab:hover {
    color: var(--__dg-ink-strong);
  }
  #__top_tabs button.top-tab:hover .__dg_icon,
  #__top_tabs button.top-tab[aria-selected="true"] .__dg_icon,
  #__top_tabs button.top-tab.active .__dg_icon {
    color: var(--__dg-ink-strong);
  }
  #__top_tabs button.top-tab[aria-selected="true"],
  #__top_tabs button.top-tab.active {
    color: var(--__dg-ink-strong);
    font-weight: 600;
  }
  #__top_tabs button.top-tab[aria-selected="true"]::after,
  #__top_tabs button.top-tab.active::after {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    height: 2px;
    background: var(--__dg-ink-strong);
  }
  #__proj_preview_bar {
    position: fixed;
    top: var(--__dg-projbar-h);
    left: 0;
    right: 0;
    height: var(--__dg-topbar-h);
    background: var(--__dg-surface-raised);
    border-bottom: 1px solid var(--__dg-line-strong);
    box-shadow: var(--__dg-shadow-sm);
    z-index: 10004;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 0 16px;
    font-family: var(--__dg-ui);
    user-select: none;
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transform: translateY(-2px);
    transition: opacity 120ms ease, transform 120ms ease, visibility 0s linear 120ms;
  }
  #__proj_preview_bar.open {
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
    transform: translateY(0);
    transition: opacity 120ms ease, transform 120ms ease, visibility 0s linear 0s;
  }
  #__proj_preview_label {
    font-family: var(--__dg-mono);
    font-size: 11px;
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--__dg-ink);
    white-space: nowrap;
    flex: 0 0 auto;
    min-width: 102px;
    padding-right: 12px;
    border-right: 1px solid var(--__dg-line);
    line-height: 1;
  }
  #__proj_preview_list {
    display: flex;
    align-items: stretch;
    gap: 20px;
    flex: 1 1 auto;
    min-width: 0;
    height: 100%;
    overflow-x: auto;
    overflow-y: hidden;
    scrollbar-width: none;
  }
  #__proj_preview_list::-webkit-scrollbar {
    display: none;
  }
  #__proj_preview_bar a.preview-tab {
    display: inline-flex;
    align-items: center;
    flex: 0 0 auto;
    height: 100%;
    padding: 10px 4px;
    color: var(--__dg-muted);
    text-decoration: none;
    font-size: 14px;
    font-weight: 500;
    line-height: 1.2;
    white-space: nowrap;
    transition: color 120ms ease;
  }
  #__proj_preview_bar a.preview-tab:hover,
  #__proj_preview_bar a.preview-tab:focus-visible {
    color: var(--__dg-ink-strong);
  }
  #__proj_preview_bar a.preview-tab.is-work {
    color: var(--__dg-ink);
  }
  #__project_bar button.proj-tab.previewing {
    color: var(--__dg-ink-strong);
  }
  #__page_utilities {
    margin-left: auto;
    display: flex;
    align-items: center;
    gap: 8px;
    flex: 0 0 auto;
  }
  #__spotlight_trigger {
    width: 72px;
    height: 36px;
    padding: 0 10px;
    border: 1px solid transparent;
    border-radius: var(--__dg-radius);
    background: var(--__dg-surface);
    color: var(--__dg-muted);
    display: inline-flex;
    align-items: center;
    justify-content: flex-start;
    cursor: pointer;
    transition: color 120ms ease, background-color 120ms ease, transform 80ms ease;
  }
  #__spotlight_trigger:hover {
    color: var(--__dg-ink-strong);
    background: var(--__dg-surface-raised);
  }
  #__spotlight_trigger:active {
    transform: scale(0.98);
  }
  #__mat_dark_btn {
    width: 36px;
    height: 36px;
    flex: 0 0 36px;
    padding: 0;
    border: 0;
    border-radius: var(--__dg-radius);
    background: transparent !important;
    box-shadow: none !important;
    color: var(--__dg-muted);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    transition: color 120ms ease, opacity 120ms ease, transform 80ms ease;
  }
  #__mat_dark_btn:hover {
    color: var(--__dg-ink-strong);
    background: transparent !important;
  }
  #__mat_dark_btn:active {
    transform: scale(0.98);
    background: transparent !important;
  }

  /* Material Viewer */
  #__material_viewer {
    position: fixed;
    top: var(--__dg-chrome-h);
    left: 0;
    right: 0;
    bottom: 0;
    background: var(--__dg-canvas);
    z-index: 10001;
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transition: opacity 150ms ease, visibility 0s linear 150ms;
  }
  body.__viewing_material #__material_viewer {
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
    transition: opacity 150ms ease, visibility 0s linear 0s;
  }
  #__material_viewer iframe.__mat_frame {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    border: 0;
    background: #ffffff;
    display: none;
  }
  #__material_viewer iframe.__mat_frame.active {
    display: block;
  }
  body.__mat_dark #__material_viewer iframe.__mat_frame:not(.__pdf_viewer_frame) {
    filter: invert(0.92) hue-rotate(180deg) brightness(0.94);
  }
  body.__mat_dark #__material_viewer iframe.__mat_frame.__pdf_viewer_frame {
    background: var(--__dg-canvas);
  }
  body.__viewing_material {
    overflow: hidden;
  }
  body.__viewing_material #__selection_comment_btn,
  body.__viewing_material #__page_breaks_controls,
  body.__viewing_material #__page_settings_panel,
  body.__viewing_material #__export_controls,
  body.__viewing_material #__reopen_history_btn,
  body.__viewing_material #__reopen_comments_btn,
  body.__viewing_material #__wc_hud,
  body.__viewing_pdf #__zoom_controls {
    display: none !important;
  }
  body.__viewing_material:not(.__viewing_pdf) #__zoom_controls {
    right: 22px;
    z-index: 10002;
  }
  body:not(.__viewing_material) .__mat_only_ctrl,
  body.__viewing_pdf .__mat_only_ctrl {
    display: none !important;
  }
  #__material_viewer iframe.__mat_frame_right {
    position: absolute;
    top: 0;
    bottom: 0;
    left: 50%;
    width: 50%;
    height: 100%;
    border: 0;
    background: #ffffff;
    display: none;
  }
  body.__mat_dark #__material_viewer iframe.__mat_frame_right {
    filter: invert(0.92) hue-rotate(180deg) brightness(0.94);
  }
  body.__mat_two_col #__material_viewer iframe.__mat_frame.active:not(.__pdf_viewer_frame) {
    width: 50%;
    right: auto;
  }
  body.__mat_two_col #__material_viewer iframe.__mat_frame_right.active {
    display: block;
  }
  #__mat_col_divider {
    display: none;
    position: absolute;
    top: 0;
    bottom: 0;
    left: 50%;
    width: 1px;
    background: var(--__dg-line-strong);
    z-index: 2;
    pointer-events: none;
  }
  body.__mat_two_col #__mat_col_divider {
    display: block;
  }

  /* Dark & Light document surface */
  body.__mat_dark main.document {
    background: #11171b !important;
    color: var(--__dg-ink) !important;
    border-color: var(--__dg-line) !important;
    box-shadow: none !important;
  }
  body:not(.__mat_dark) main.document {
    box-shadow: none !important;
    border-color: var(--__dg-line);
  }
  body.__mat_dark main.document.__page_clone {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
  }
  body.__mat_dark main.document h1,
  body.__mat_dark main.document h2,
  body.__mat_dark main.document h3,
  body.__mat_dark main.document h4,
  body.__mat_dark main.document strong {
    color: var(--__dg-ink-strong) !important;
  }
  body.__mat_dark main.document a {
    color: var(--__dg-accent) !important;
  }
  body.__mat_dark main.document code,
  body.__mat_dark main.document pre {
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink-strong);
    border-radius: var(--__dg-radius-sm);
  }
  body.__mat_dark main.document section {
    border-color: var(--__dg-line) !important;
  }
  body.__mat_dark main.document .callout {
    background: var(--__dg-surface-raised) !important;
    color: var(--__dg-muted) !important;
    border-left-color: var(--__dg-line-strong) !important;
  }
  ins.__diff_add {
    background: var(--__dg-good-soft);
    color: inherit;
    text-decoration: none;
    border-radius: 2px;
  }
  del.__diff_del {
    background: var(--__dg-danger-soft);
    color: var(--__dg-danger);
    text-decoration: line-through;
    border-radius: 0;
  }
  ins.__diff_add.__diff_focus,
  del.__diff_del.__diff_focus {
    outline: 2px solid var(--__dg-focus);
    outline-offset: 1px;
  }

  /* Inline comment highlights */
  mark.__comment_hl {
    background: var(--__dg-caution-soft);
    border-bottom: 2px solid var(--__dg-caution);
    color: inherit;
    border-radius: 2px;
    cursor: pointer;
    padding: 0 1px;
    transition: background-color 120ms ease, outline-color 120ms ease;
  }
  mark.__comment_hl:hover,
  mark.__comment_hl.active {
    background: color-mix(in srgb, var(--__dg-caution) 28%, transparent);
  }
  mark.__comment_hl.resolved {
    background: transparent;
    border-bottom: 1px dashed var(--__dg-line-strong);
  }
  mark.__comment_hl.author-agent {
    background: var(--__dg-derived-soft);
    border-bottom-color: var(--__dg-derived);
  }
  mark.__comment_hl.author-agent:hover,
  mark.__comment_hl.author-agent.active {
    background: color-mix(in srgb, var(--__dg-derived) 28%, transparent);
  }
  mark.__comment_hl.author-user {
    background: var(--__dg-accent-soft);
    border-bottom-color: var(--__dg-accent);
  }
  mark.__comment_hl.author-user:hover,
  mark.__comment_hl.author-user.active {
    background: color-mix(in srgb, var(--__dg-accent) 26%, transparent);
  }

  /* Left Sidebar: Edit History */
  #__history_sidebar {
    position: fixed;
    top: var(--__dg-chrome-h);
    left: 0;
    bottom: 0;
    width: 230px;
    background: var(--__dg-surface);
    color: var(--__dg-ink);
    font-family: var(--__dg-ui);
    font-size: 13.5px;
    padding: 12px 10px 20px;
    overflow-y: auto;
    z-index: 9999;
    border-right: 1px solid var(--__dg-line);
    user-select: none;
    transform: translateX(0);
    scrollbar-color: var(--__dg-line-strong) transparent;
    scrollbar-width: thin;
  }
  body.__ui_ready #__history_sidebar,
  body.__ui_ready #__comments_sidebar {
    transition: transform 150ms ease;
  }
  body.__history_collapsed #__history_sidebar {
    transform: translateX(-102%);
    pointer-events: none;
  }
  body.__comments_collapsed #__comments_sidebar {
    transform: translateX(102%);
    pointer-events: none;
  }
  #__history_header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin: 0 0 8px;
    padding: 0 0 0 6px;
  }
  #__history_header h3 {
    margin: 0;
    font-family: var(--__dg-mono);
    font-size: 12px;
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--__dg-muted);
  }
  .__hist_list {
    list-style: none;
    margin: 0;
    padding: 4px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  a.hist-item {
    display: block;
    padding: 6px 8px;
    border-radius: var(--__dg-radius-sm);
    color: var(--__dg-muted);
    text-decoration: none;
    line-height: 1.35;
    font-size: 13.5px;
    transition: background-color 120ms ease, color 120ms ease;
  }
  a.hist-item:hover {
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink-strong);
  }
  a.hist-item.active,
  a.hist-item[aria-current="page"] {
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink-strong);
    font-weight: 600;
  }
  .hist-meta {
    display: block;
    margin-top: 2px;
    font-family: var(--__dg-mono);
    font-size: 11px;
    font-weight: 400;
    color: var(--__dg-faint);
    overflow-wrap: anywhere;
  }
  .hist-hash {
    font-family: var(--__dg-mono);
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.02em;
  }
  #__diff_nav {
    display: none;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    margin: 0 4px 10px;
    padding: 4px 6px;
    background: var(--__dg-surface-raised);
    border: 1px solid var(--__dg-line);
    border-radius: var(--__dg-radius);
    font-size: 12px;
    color: var(--__dg-muted);
  }
  #__diff_nav.visible {
    display: flex;
  }
  #__diff_nav button {
    width: 28px;
    height: 28px;
    padding: 0;
    border: 0;
    border-radius: var(--__dg-radius-sm);
    background: transparent;
    color: var(--__dg-muted);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    transition: color 120ms ease, background-color 120ms ease, transform 80ms ease;
  }
  #__diff_nav button:hover {
    color: var(--__dg-ink-strong);
    background: var(--__dg-surface);
  }
  #__diff_nav button:active {
    transform: scale(0.98);
  }
  #__diff_nav_label {
    font-family: var(--__dg-mono);
    font-size: 11.5px;
    font-variant-numeric: tabular-nums;
    font-weight: 500;
    color: var(--__dg-ink);
  }

  /* Right Sidebar: Comments */
  #__comments_sidebar {
    position: fixed;
    top: var(--__dg-chrome-h);
    right: 0;
    bottom: 0;
    width: 340px;
    background: var(--__dg-surface);
    color: var(--__dg-ink);
    font-family: var(--__dg-ui);
    font-size: 13.5px;
    z-index: 9999;
    display: flex;
    flex-direction: column;
    border-left: 1px solid var(--__dg-line);
    padding-bottom: 58px;
    transform: translateX(0);
  }
  #__comments_header {
    padding: 12px 14px 0;
    flex-shrink: 0;
  }
  #__comments_header_top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 8px;
  }
  #__comments_header_left {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  #__comments_header h3 {
    margin: 0;
    font-family: var(--__dg-mono);
    font-size: 12px;
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--__dg-muted);
  }
  #__comments_count {
    font-family: var(--__dg-mono);
    font-variant-numeric: tabular-nums;
  }
  #__comments_filters {
    display: flex;
    gap: 20px;
    border-bottom: 1px solid var(--__dg-line);
  }
  #__comments_filters button {
    position: relative;
    background: transparent;
    color: var(--__dg-muted);
    border: 0;
    padding: 10px 4px;
    font-family: var(--__dg-ui);
    font-size: 14px;
    font-weight: 500;
    cursor: pointer;
    transition: color 120ms ease;
  }
  #__comments_filters button:hover {
    color: var(--__dg-ink-strong);
  }
  #__comments_filters button[aria-selected="true"],
  #__comments_filters button.active {
    color: var(--__dg-ink-strong);
    font-weight: 600;
  }
  #__comments_filters button[aria-selected="true"]::after,
  #__comments_filters button.active::after {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    bottom: -1px;
    height: 2px;
    background: var(--__dg-ink-strong);
  }
  #__comments_list {
    flex: 1;
    overflow-y: auto;
    padding: 12px 14px 24px;
    scrollbar-color: var(--__dg-line-strong) transparent;
    scrollbar-width: thin;
  }
  .c-empty {
    color: var(--__dg-muted);
    font-size: 13.5px;
    text-align: center;
    padding: 24px 8px;
  }
  .c-card {
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink);
    border: 1px solid transparent;
    border-radius: var(--__dg-radius);
    padding: 12px;
    margin-bottom: 12px;
    cursor: pointer;
    transition: border-color 120ms ease, opacity 120ms ease;
  }
  .c-card:hover {
    border-color: var(--__dg-line);
  }
  .c-card.active {
    border-color: var(--__dg-line-strong);
  }
  .c-card.resolved {
    opacity: 0.68;
  }
  .c-meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 6px;
  }
  .c-author {
    font-weight: 600;
    font-size: 13px;
    color: var(--__dg-ink-strong);
  }
  .c-quote {
    font-size: 12.5px;
    font-style: italic;
    color: var(--__dg-muted);
    border-left: 2px solid var(--__dg-line);
    padding-left: 8px;
    margin: 4px 0 8px;
    display: -webkit-box;
    -webkit-line-clamp: 3;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .c-note {
    font-size: 12px;
    color: var(--__dg-caution);
    margin: 0 0 6px;
  }
  .c-body {
    font-size: 13.5px;
    line-height: 1.5;
    color: var(--__dg-ink);
    white-space: pre-wrap;
    word-break: break-word;
  }
  .c-replies {
    margin-top: 10px;
    padding-top: 8px;
    border-top: 1px solid var(--__dg-line);
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .c-reply {
    font-size: 13px;
    padding-left: 10px;
    border-left: 2px solid var(--__dg-line);
  }
  .c-reply-author {
    font-weight: 600;
    color: var(--__dg-ink-strong);
    font-size: 12px;
    margin-bottom: 2px;
  }
  .c-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    margin-top: 10px;
  }
  .c-reply-form,
  #__new_comment_box {
    margin-top: 12px;
    background: var(--__dg-surface-raised);
    border: 1px solid var(--__dg-line);
    border-radius: var(--__dg-radius);
    padding: 12px;
  }
  .__dg_field {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin-bottom: 10px;
    min-width: 0;
  }
  .__dg_label {
    font-family: var(--__dg-ui);
    font-size: 13.5px;
    font-weight: 500;
    color: var(--__dg-ink-strong);
    line-height: 1.3;
  }
  .__dg_input,
  .__dg_textarea {
    width: 100%;
    min-width: 0;
    background: var(--__dg-surface);
    color: var(--__dg-ink);
    border: 1px solid transparent;
    border-radius: var(--__dg-radius);
    padding: 9px 12px;
    font-family: var(--__dg-ui);
    font-size: 14px;
    line-height: 1.45;
    transition: background-color 120ms ease, border-color 120ms ease;
  }
  .__dg_input:hover:not(:disabled),
  .__dg_textarea:hover:not(:disabled) {
    background: var(--__dg-canvas);
  }
  .__dg_input:focus,
  .__dg_textarea:focus {
    outline: 2px solid var(--__dg-focus);
    outline-offset: 2px;
  }
  .__dg_textarea {
    min-height: 80px;
    resize: vertical;
  }
  .__dg_input[aria-invalid="true"],
  .__dg_textarea[aria-invalid="true"] {
    border-color: var(--__dg-danger) !important;
    border-radius: 0 !important;
  }
  .__dg_input_error {
    font-size: 12px;
    color: var(--__dg-danger);
    line-height: 1.35;
  }
  .c-form-btns {
    display: flex;
    gap: 8px;
    justify-content: flex-end;
    margin-top: 8px;
  }

  /* Reopen Sidebar Triggers */
  #__reopen_history_btn,
  #__reopen_comments_btn {
    position: fixed;
    z-index: 10001;
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink);
    border: 1px solid color-mix(in srgb, var(--__dg-line) 50%, transparent);
    border-radius: var(--__dg-radius);
    padding: 7px 12px;
    font-family: var(--__dg-ui);
    font-size: 13px;
    font-weight: 500;
    box-shadow: var(--__dg-shadow-sm);
    user-select: none;
    opacity: 0;
    pointer-events: none;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    transition: opacity 150ms ease, background-color 120ms ease, color 120ms ease, transform 80ms ease;
  }
  #__reopen_history_btn {
    top: calc(var(--__dg-chrome-h) + 10px);
    left: 12px;
  }
  #__reopen_comments_btn {
    top: calc(var(--__dg-chrome-h) + 130px);
    right: 14px;
  }
  body.__history_collapsed #__reopen_history_btn,
  body.__comments_collapsed #__reopen_comments_btn {
    opacity: 1;
    pointer-events: auto;
  }
  #__reopen_history_btn:hover,
  #__reopen_comments_btn:hover {
    background: var(--__dg-surface);
    color: var(--__dg-ink-strong);
  }
  #__reopen_history_btn:active,
  #__reopen_comments_btn:active {
    transform: scale(0.98);
  }

  /* Floating "+ Comment" button on selection */
  #__selection_comment_btn {
    position: fixed;
    display: none;
    align-items: center;
    gap: 6px;
    z-index: 10005;
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink-strong);
    border: 1px solid var(--__dg-line-strong);
    border-radius: var(--__dg-radius);
    padding: 6px 12px;
    font-family: var(--__dg-ui);
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    box-shadow: var(--__dg-shadow-sm);
    transition: background-color 120ms ease, transform 80ms ease;
  }
  #__selection_comment_btn:hover {
    background: var(--__dg-surface);
  }
  #__selection_comment_btn:active {
    transform: scale(0.98);
  }

  /* Floating Document Controls */
  #__zoom_controls,
  #__page_breaks_controls,
  #__export_controls {
    position: fixed;
    right: 350px;
    z-index: 10001;
    display: flex;
    align-items: center;
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink);
    border: 1px solid var(--__dg-line);
    border-radius: var(--__dg-radius);
    box-shadow: var(--__dg-shadow-sm);
    font-family: var(--__dg-ui);
    user-select: none;
  }
  body.__ui_ready #__zoom_controls,
  body.__ui_ready #__page_breaks_controls,
  body.__ui_ready #__export_controls,
  body.__ui_ready #__wc_hud {
    transition: right 150ms ease, background-color 120ms ease, border-color 120ms ease;
  }
  body.__comments_collapsed #__zoom_controls,
  body.__comments_collapsed #__page_breaks_controls,
  body.__comments_collapsed #__export_controls,
  body.__comments_collapsed #__wc_hud {
    right: 14px;
  }

  #__zoom_controls {
    top: calc(var(--__dg-chrome-h) + 10px);
    padding: 2px;
    gap: 2px;
  }
  #__zoom_controls button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 28px;
    height: 28px;
    padding: 0 6px;
    background: transparent;
    color: var(--__dg-muted);
    border: 0;
    border-radius: var(--__dg-radius-sm);
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    transition: background-color 120ms ease, color 120ms ease, transform 80ms ease;
  }
  #__zoom_controls button:hover {
    background: var(--__dg-surface);
    color: var(--__dg-ink-strong);
  }
  #__zoom_controls button:active {
    transform: scale(0.98);
  }
  #__zoom_controls #__zoom_label {
    min-width: 46px;
    font-family: var(--__dg-mono);
    font-variant-numeric: tabular-nums;
    color: var(--__dg-ink);
  }
  #__zoom_controls .__zoom_pipe {
    display: block;
    width: 1px;
    height: 18px;
    background: var(--__dg-line-strong);
    margin: 0 2px;
    flex-shrink: 0;
  }
  #__zoom_controls #__mat_twocol_btn.active {
    background: var(--__dg-accent-soft);
    color: var(--__dg-accent);
  }

  #__page_breaks_controls {
    top: calc(var(--__dg-chrome-h) + 50px);
    padding: 0;
    overflow: hidden;
  }
  body.__show_page_breaks #__page_breaks_controls {
    background: var(--__dg-action-primary);
    border-color: var(--__dg-line-strong);
  }
  #__page_breaks_btn {
    background: transparent;
    color: var(--__dg-ink);
    border: 0;
    padding: 7px 11px;
    font-family: var(--__dg-ui);
    font-size: 12.5px;
    font-weight: 500;
    line-height: 1.2;
    cursor: pointer;
    transition: background-color 120ms ease, color 120ms ease, transform 80ms ease;
  }
  #__page_breaks_btn:hover {
    background: var(--__dg-surface);
    color: var(--__dg-ink-strong);
  }
  #__page_breaks_btn.active {
    color: var(--__dg-ink-strong);
    font-weight: 600;
  }
  #__page_breaks_btn.active:hover {
    background: var(--__dg-action-primary-hover);
  }
  #__page_breaks_btn:active,
  #__page_settings_btn:active {
    transform: scale(0.98);
  }
  .__page_breaks_pipe {
    display: none;
    width: 1px;
    height: 18px;
    background: var(--__dg-line-strong);
    flex-shrink: 0;
  }
  body.__show_page_breaks .__page_breaks_pipe {
    display: block;
  }
  #__page_settings_btn {
    display: none;
    align-items: center;
    justify-content: center;
    width: 30px;
    height: 30px;
    background: transparent;
    color: var(--__dg-ink-strong);
    border: 0;
    padding: 0;
    cursor: pointer;
    transition: background-color 120ms ease, transform 80ms ease;
  }
  body.__show_page_breaks #__page_settings_btn {
    display: inline-flex;
  }
  #__page_settings_btn:hover,
  #__page_settings_btn.open {
    background: var(--__dg-action-primary-hover);
  }

  /* Page Settings Popover */
  #__page_settings_panel {
    display: none;
    position: fixed;
    top: calc(var(--__dg-chrome-h) + 90px);
    right: 52px;
    z-index: 10006;
    width: 268px;
    max-width: calc(100vw - 24px);
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink);
    border: 1px solid var(--__dg-line-strong);
    border-radius: var(--__dg-radius);
    padding: 16px;
    box-shadow: var(--__dg-shadow);
    font-family: var(--__dg-ui);
    font-size: 13.5px;
    user-select: none;
  }
  body.__comments_collapsed #__page_settings_panel {
    top: calc(var(--__dg-chrome-h) + 170px);
    right: 14px;
  }
  body.__show_page_breaks #__page_settings_panel.open {
    display: block;
  }
  #__page_settings_panel .__ps_header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 12px;
    padding-bottom: 8px;
    border-bottom: 1px solid var(--__dg-line);
  }
  #__page_settings_panel .__ps_title {
    font-family: var(--__dg-mono);
    font-size: 12px;
    font-weight: 500;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--__dg-muted);
  }
  #__page_settings_panel .__ps_row {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin-bottom: 12px;
  }
  #__page_settings_panel .__ps_row:last-child {
    margin-bottom: 0;
  }
  #__page_settings_panel .__ps_label_row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
  }
  #__page_settings_panel .__ps_val {
    font-family: var(--__dg-mono);
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    color: var(--__dg-muted);
    text-align: right;
  }

  /* Custom Editable Comboboxes (design-guide Controls §2) */
  .__dg_combo {
    position: relative;
    width: 100%;
    min-width: 0;
  }
  .__dg_combo_field {
    position: relative;
    width: 100%;
  }
  .__dg_combo_input {
    display: block;
    width: 100%;
    min-width: 0;
    padding: 9px 36px 9px 14px;
    border: 1px solid transparent;
    border-radius: var(--__dg-radius);
    background: var(--__dg-surface);
    color: var(--__dg-ink);
    font-family: var(--__dg-ui);
    font-size: 14px;
    line-height: 1.3;
    transition: background-color 120ms ease;
  }
  .__dg_combo_input:hover {
    background: var(--__dg-canvas);
  }
  .__dg_combo_input:focus {
    outline: 2px solid var(--__dg-focus);
    outline-offset: 2px;
  }
  .__dg_combo_chevron {
    position: absolute;
    top: 50%;
    right: 13px;
    width: 14px;
    height: 14px;
    transform: translateY(-50%);
    transition: transform 150ms ease;
    color: var(--__dg-muted);
    pointer-events: none;
  }
  .__dg_combo_input[aria-expanded="true"] + .__dg_combo_chevron {
    transform: translateY(-50%) rotate(180deg);
  }
  .__dg_combo_menu {
    position: absolute;
    top: calc(100% + 6px);
    left: 0;
    z-index: 40;
    width: 100%;
    max-height: 240px;
    overflow-y: auto;
    overflow-x: hidden;
    margin: 0;
    padding: 2px;
    list-style: none;
    background: var(--__dg-surface-raised);
    border: 1px solid transparent;
    border-radius: var(--__dg-radius);
    box-shadow: var(--__dg-shadow);
    display: none;
  }
  .__dg_combo_menu.open {
    display: block;
  }
  .__dg_combo_option,
  .__dg_combo_empty {
    display: flex;
    align-items: center;
    width: 100%;
    min-height: 28px;
    padding: 3px 10px;
    font-size: 13.5px;
    line-height: 1.35;
    border-radius: var(--__dg-radius-sm);
    color: var(--__dg-ink);
    white-space: normal;
    overflow-wrap: break-word;
  }
  .__dg_combo_option {
    cursor: pointer;
    transition: background-color 100ms ease;
  }
  .__dg_combo_option:hover,
  .__dg_combo_option.active {
    background: var(--__dg-surface);
    color: var(--__dg-ink-strong);
  }
  .__dg_combo_option.selected {
    color: var(--__dg-ink-strong);
    font-weight: 600;
  }
  .__dg_combo_option[hidden],
  .__dg_combo_empty[hidden] {
    display: none;
  }
  .__dg_combo_empty {
    color: var(--__dg-muted);
  }
  @media (pointer: coarse) {
    .__dg_combo_option,
    .__dg_combo_empty {
      min-height: 44px;
      padding-top: 10px;
      padding-bottom: 10px;
    }
  }

  /* Range Sliders (design-guide Controls §4) */
  .__dg_range {
    --range-fill: var(--__dg-control-selected);
    --range-progress: 50%;
    appearance: none;
    -webkit-appearance: none;
    display: block;
    width: 100%;
    min-width: 0;
    height: 36px;
    margin: 0;
    background: transparent;
    cursor: pointer;
  }
  .__dg_range::-webkit-slider-runnable-track {
    height: 4px;
    border-radius: var(--__dg-radius-pill);
    background: linear-gradient(to right, var(--range-fill) var(--range-progress), var(--__dg-line-strong) var(--range-progress));
  }
  .__dg_range::-webkit-slider-thumb {
    appearance: none;
    -webkit-appearance: none;
    width: 18px;
    height: 18px;
    margin-top: -7px;
    border: 0;
    border-radius: 50%;
    background: var(--range-fill);
    cursor: pointer;
  }
  .__dg_range::-moz-range-track {
    height: 4px;
    border: 0;
    border-radius: var(--__dg-radius-pill);
    background: linear-gradient(to right, var(--range-fill) var(--range-progress), var(--__dg-line-strong) var(--range-progress));
  }
  .__dg_range::-moz-range-thumb {
    width: 18px;
    height: 18px;
    border: 0;
    border-radius: 50%;
    background: var(--range-fill);
    cursor: pointer;
  }
  .__dg_range:hover:not(:disabled) {
    --range-fill: var(--__dg-control-selected-hover);
  }

  /* Export Control Pill */
  #__export_controls {
    top: calc(var(--__dg-chrome-h) + 90px);
    padding: 3px 4px 3px 9px;
    gap: 6px;
  }
  #__export_controls .__export_label {
    font-family: var(--__dg-mono);
    font-size: 11px;
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--__dg-muted);
    line-height: 1;
    pointer-events: none;
  }
  #__export_controls .__export_row {
    display: flex;
    align-items: center;
    gap: 2px;
  }
  #__export_controls button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 5px;
    background: transparent;
    color: var(--__dg-ink);
    border: 0;
    border-radius: var(--__dg-radius-sm);
    padding: 5px 7px;
    font-family: var(--__dg-ui);
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    line-height: 1;
    transition: background-color 120ms ease, color 120ms ease, transform 80ms ease;
  }
  #__export_controls button:hover:not(:disabled) {
    background: var(--__dg-surface);
    color: var(--__dg-ink-strong);
  }
  #__export_controls button:active:not(:disabled) {
    transform: scale(0.98);
  }
  #__export_controls button:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }
  #__export_controls .__export_pipe {
    width: 1px;
    height: 14px;
    background: var(--__dg-line);
    pointer-events: none;
  }

  /* Paged View */
  main.document {
    position: relative;
    transform-origin: top center;
  }
  @media screen {
    body:not(.__show_page_breaks) > main.document {
      padding-left: calc(2.25rem / var(--__doc_zoom, 1)) !important;
      padding-right: calc(2.25rem / var(--__doc_zoom, 1)) !important;
      font-family: var(--__dg-ui) !important;
      font-size: 12pt !important;
      line-height: 1.6 !important;
    }
  }
  body.__show_page_breaks hr.page-break {
    display: none;
  }
  body.__show_page_breaks > main.document {
    box-sizing: border-box !important;
    width: var(--__paper_w, 816px) !important;
    min-width: var(--__paper_w, 816px) !important;
    max-width: var(--__paper_w, 816px) !important;
    margin-left: auto !important;
    margin-right: auto !important;
    border: none !important;
    box-shadow: none !important;
  }
  body.__paged_active > main.document {
    position: fixed !important;
    left: -99999px !important;
    top: 0 !important;
    visibility: hidden !important;
    pointer-events: none !important;
  }
  #__paged_view {
    display: none;
    position: relative;
    width: fit-content;
    flex-direction: column;
    align-items: center;
    gap: 24px;
    padding: 4px 0 36px;
    margin: 0 auto;
    transform-origin: top center;
  }
  body.__paged_active #__paged_view {
    display: flex;
  }
  .__page_sheet {
    position: relative;
    box-sizing: border-box;
    background: #ffffff;
    color: #172027;
    border: 1px solid var(--__dg-line);
    box-shadow: none;
    flex-shrink: 0;
    overflow: hidden;
  }
  body.__mat_dark .__page_sheet {
    background: #11171b;
    color: var(--__dg-ink);
    border-color: var(--__dg-line);
    box-shadow: none;
  }
  .__page_viewport {
    position: relative;
    width: 100%;
    overflow: hidden;
  }
  .__page_clone {
    position: relative !important;
    left: auto !important;
    top: auto !important;
    visibility: visible !important;
    pointer-events: auto !important;
    width: 100% !important;
    min-width: 0 !important;
    max-width: none !important;
    margin: 0 !important;
    padding: 0 !important;
    border: none !important;
    box-shadow: none !important;
    background: transparent !important;
  }
  .__page_footer_num {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 18px;
    text-align: center;
    font-family: var(--__dg-mono);
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    letter-spacing: 0.04em;
    color: var(--__dg-muted);
    pointer-events: none;
    user-select: none;
  }

  /* Word-count HUD */
  #__wc_hud {
    position: fixed;
    bottom: 16px;
    right: 16px;
    z-index: 10003;
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink);
    border: 1px solid var(--__dg-line);
    border-radius: var(--__dg-radius);
    padding: 6px 12px;
    font-family: var(--__dg-mono);
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    box-shadow: var(--__dg-shadow-sm);
    user-select: none;
  }
  #__wc_hud.has-selection {
    border-color: var(--__dg-line-strong);
    color: var(--__dg-ink-strong);
  }
  #__wc_hud .wc-over {
    color: var(--__dg-danger);
    font-weight: 600;
  }
  #__wc_hud .wc-ok,
  #__wc_hud .wc-under {
    color: var(--__dg-ink);
    font-weight: 500;
  }

  /* Per-section margin brackets */
  [data-word-max],
  [data-word-limit] {
    position: relative;
  }
  .__section_wc_bracket {
    position: absolute;
    width: 18px;
    border-top: 1.5px solid var(--__dg-line-strong);
    border-right: 1.5px solid var(--__dg-line-strong);
    border-bottom: 1.5px solid var(--__dg-line-strong);
    border-radius: 0 var(--__dg-radius-sm) var(--__dg-radius-sm) 0;
    pointer-events: none;
    z-index: 5;
  }
  .__section_wc_bracket.over {
    border-color: var(--__dg-danger);
    border-radius: 0;
  }
  .__section_wc_badge {
    position: absolute;
    top: 50%;
    left: 100%;
    transform: translate(-50%, -50%);
    font-family: var(--__dg-mono);
    font-size: 10.5px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    line-height: 1.15;
    text-align: center;
    padding: 3px 5px;
    border-radius: var(--__dg-radius);
    border: 1px solid var(--__dg-line);
    background: var(--__dg-surface-raised);
    color: var(--__dg-muted);
    user-select: none;
    white-space: nowrap;
    pointer-events: auto;
  }
  .__section_wc_badge .__wc_num {
    display: block;
    padding-bottom: 2px;
    border-bottom: 1px solid currentColor;
    line-height: 1.05;
  }
  .__section_wc_badge .__wc_den {
    display: block;
    padding-top: 2px;
    line-height: 1.05;
  }
  .__section_wc_badge.over {
    background: var(--__dg-danger-soft);
    border-color: var(--__dg-danger);
    border-radius: 0 !important;
    color: var(--__dg-danger);
    font-weight: 600;
  }

  /* Dialogs: Modal, Spotlight, Shortcuts, Mobile Drawer */
  dialog.__dg_dialog {
    font-family: var(--__dg-ui);
    color: var(--__dg-ink);
    background: var(--__dg-surface-raised);
    border: 1px solid var(--__dg-line-strong);
    border-radius: var(--__dg-radius);
    box-shadow: var(--__dg-shadow);
    padding: 0;
  }
  dialog.__dg_dialog::backdrop {
    background: var(--__dg-backdrop);
    backdrop-filter: blur(4px);
    -webkit-backdrop-filter: blur(4px);
  }
  dialog.__dg_modal {
    position: fixed;
    inset: 0;
    margin: auto;
    padding: 24px;
    width: min(480px, 90vw);
    max-height: calc(100vh - 32px);
    overflow-y: auto;
    z-index: 10020;
  }
  .__dg_modal_header {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 16px;
  }
  .__dg_modal_title {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.3;
    color: var(--__dg-ink-strong);
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .__dg_modal_body {
    font-size: 14px;
    line-height: 1.6;
    color: var(--__dg-muted);
    margin: 0 0 24px;
  }
  .__dg_modal_footer {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: flex-end;
    gap: 12px;
  }

  dialog.__dg_spotlight {
    position: fixed;
    inset: 12vh 0 auto;
    width: min(600px, calc(100vw - 32px));
    max-height: min(560px, calc(100vh - 24vh));
    margin: 0 auto;
    overflow: hidden;
    z-index: 10025;
  }
  .__dg_spotlight_field {
    position: relative;
  }
  .__dg_spotlight_search_icon {
    position: absolute;
    top: 50%;
    left: 16px;
    width: 15px;
    height: 15px;
    color: var(--__dg-faint);
    transform: translateY(-50%);
    pointer-events: none;
  }
  .__dg_spotlight_input {
    width: 100%;
    height: 52px;
    padding: 0 16px 0 42px;
    border: 0;
    border-bottom: 1px solid var(--__dg-line);
    border-radius: 0;
    outline: 0;
    background: transparent;
    color: var(--__dg-ink-strong);
    font-family: var(--__dg-ui);
    font-size: 15px;
  }
  .__dg_spotlight_input:focus-visible {
    outline: none !important;
  }
  .__dg_spotlight_input::placeholder {
    color: var(--__dg-muted);
  }
  .__dg_spotlight_input::-webkit-search-cancel-button {
    display: none;
  }
  .__dg_spotlight_results {
    max-height: min(456px, calc(100vh - 24vh - 54px));
    overflow-y: auto;
    list-style: none;
    margin: 0;
    padding: 4px;
    scrollbar-color: var(--__dg-line-strong) transparent;
    scrollbar-width: thin;
  }
  .__dg_spotlight_option,
  .__dg_spotlight_empty {
    padding: 7px 10px;
    color: var(--__dg-ink);
    font-size: 14px;
    line-height: 1.35;
    overflow-wrap: break-word;
  }
  .__dg_spotlight_option {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 24px;
    border-radius: var(--__dg-radius-sm);
    cursor: pointer;
  }
  .__dg_spotlight_option[hidden],
  .__dg_spotlight_empty[hidden] {
    display: none;
  }
  .__dg_spotlight_option:hover,
  .__dg_spotlight_option.active {
    background: var(--__dg-surface);
    color: var(--__dg-ink-strong);
    font-weight: 600;
  }
  .__dg_spotlight_label {
    min-width: 0;
    overflow-wrap: break-word;
  }
  .__dg_shortcut_keys {
    display: inline-flex;
    align-items: center;
    justify-content: flex-end;
    gap: 3px;
    flex: 0 0 auto;
    font-weight: 400;
  }
  .__dg_spotlight_empty {
    color: var(--__dg-muted);
  }

  dialog.__dg_shortcuts_modal {
    max-width: 420px;
    max-height: min(620px, calc(100vh - 32px));
  }
  .__dg_shortcuts_modal .__dg_modal_body {
    margin-bottom: 0;
  }
  .__dg_shortcut_list {
    margin: 0;
    display: grid;
  }
  .__dg_shortcut_row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px 24px;
    padding: 10px 0;
    border-bottom: 1px solid var(--__dg-line);
  }
  .__dg_shortcut_row:first-child { padding-top: 0; }
  .__dg_shortcut_row:last-child { padding-bottom: 0; border-bottom: 0; }
  .__dg_shortcut_row dt {
    color: var(--__dg-ink);
    font-weight: 500;
    font-size: 13.5px;
  }
  .__dg_shortcut_row dd {
    margin: 0;
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: flex-end;
    gap: 4px;
    color: var(--__dg-muted);
    white-space: nowrap;
  }

  /* Mobile History Drawer */
  html.__dg_toc_open {
    overflow: hidden;
  }
  dialog.__dg_drawer {
    position: fixed;
    inset: 0 auto 0 0;
    margin: 0;
    padding: 0;
    width: min(320px, calc(100vw - 48px));
    height: 100vh;
    height: 100dvh;
    max-width: none;
    max-height: none;
    border: 0;
    border-right: 1px solid var(--__dg-line-strong);
    border-radius: 0;
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink);
    box-shadow: var(--__dg-shadow);
    overflow: hidden;
    z-index: 10030;
  }
  dialog.__dg_drawer[open] {
    display: flex;
    flex-direction: column;
    animation: __dg_drawer_in 220ms ease-out;
  }
  @keyframes __dg_drawer_in {
    from { transform: translateX(-100%); }
    to { transform: translateX(0); }
  }
  .__dg_drawer_header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex: 0 0 auto;
    gap: 12px;
    padding: 12px 12px 12px 20px;
    border-bottom: 1px solid var(--__dg-line);
  }
  .__dg_drawer_header h2 {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    color: var(--__dg-ink-strong);
  }
  .__dg_drawer_close {
    width: 44px;
    height: 44px;
  }
  .__dg_drawer_body {
    flex: 1 1 auto;
    min-height: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: 8px 12px 20px;
  }
  .__dg_drawer_body a.hist-item {
    min-height: 44px;
    display: flex;
    flex-direction: column;
    justify-content: center;
  }

  /* Tooltip */
  #__dg_tooltip {
    position: fixed;
    top: 0;
    left: 0;
    width: max-content;
    max-width: min(360px, calc(100vw - 24px));
    background: var(--__dg-surface-raised);
    color: var(--__dg-ink-strong);
    border: 1px solid var(--__dg-line-strong);
    border-radius: var(--__dg-radius-sm);
    padding: 5px 10px;
    font-family: var(--__dg-ui);
    font-size: 12px;
    line-height: 1.35;
    white-space: normal;
    overflow-wrap: anywhere;
    pointer-events: none;
    box-shadow: var(--__dg-shadow-sm);
    z-index: 10040;
  }
  #__dg_tooltip[hidden] {
    display: none;
  }

  /* Toast Stack & History */
  #__dg_toast_container {
    position: fixed;
    right: 0;
    bottom: 54px;
    z-index: 10015;
    width: min(400px, 100vw);
    max-height: calc(100vh - 70px);
    padding: 12px 16px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    overflow-y: auto;
    overscroll-behavior: contain;
    scrollbar-color: var(--__dg-line-strong) transparent;
    scrollbar-width: thin;
    pointer-events: none;
    transition: max-height 240ms ease;
  }
  #__dg_toast_container.has-history {
    pointer-events: auto;
  }
  #__dg_toast_container.is-resting {
    max-height: 84px;
    overflow: hidden;
  }
  #__dg_toast_container.is-resting:hover,
  #__dg_toast_container.is-resting:focus-within {
    max-height: min(320px, calc(100vh - 70px));
    overflow-y: auto;
  }
  .__dg_toast {
    flex: 0 0 auto;
    pointer-events: auto;
    background: var(--__dg-surface-raised);
    border: 1px solid transparent;
    border-radius: var(--__dg-radius);
    box-shadow: var(--__dg-shadow);
    font-family: var(--__dg-ui);
    font-size: 13.5px;
    display: flex;
    align-items: center;
    overflow: hidden;
    min-width: 280px;
    max-width: 360px;
    margin-left: auto;
    animation: __dg_toast_in 280ms cubic-bezier(0.16, 1, 0.3, 1);
    transition: opacity 620ms ease, transform 620ms cubic-bezier(0.16, 1, 0.3, 1), box-shadow 620ms ease;
  }
  .__dg_toast[data-tone="caution"] {
    border-radius: var(--__dg-radius-sm);
  }
  .__dg_toast[data-tone="danger"] {
    border-radius: 0;
  }
  .__dg_toast.is-archived {
    opacity: 0.2;
    transform: translate(18px, 42px);
    box-shadow: var(--__dg-shadow-sm);
  }
  #__dg_toast_container:hover .__dg_toast.is-archived,
  #__dg_toast_container:focus-within .__dg_toast.is-archived {
    opacity: 0.86;
    transform: translate(0, 0);
  }
  @keyframes __dg_toast_in {
    from { transform: translateY(16px); opacity: 0; }
    to { transform: translateY(0); opacity: 1; }
  }
  .__dg_toast_main {
    flex: 1;
    min-width: 0;
    padding: 12px 16px;
    display: flex;
    align-items: center;
    gap: 12px;
    background: transparent;
    border: 0;
    color: var(--__dg-ink-strong);
    text-align: left;
    cursor: pointer;
    font-family: var(--__dg-ui);
    font-size: 13.5px;
  }
  .__dg_toast_main:hover {
    background: var(--__dg-surface);
  }
  .__dg_toast_icon {
    color: var(--__dg-good);
    flex-shrink: 0;
  }
  .__dg_toast[data-tone="caution"] .__dg_toast_icon {
    color: var(--__dg-caution);
  }
  .__dg_toast[data-tone="danger"] .__dg_toast_icon {
    color: var(--__dg-danger);
  }
  .__dg_toast[data-tone="neutral"] .__dg_toast_icon {
    color: var(--__dg-muted);
  }
  .__dg_toast_msg {
    flex: 1;
    min-width: 0;
    overflow-wrap: break-word;
  }
  .__dg_toast_history_list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
  }
  .__dg_toast_history_item {
    display: grid;
    grid-template-columns: 16px minmax(0, 1fr);
    gap: 12px;
    padding: 12px 0;
    border-bottom: 1px solid var(--__dg-line);
  }
  .__dg_toast_history_item:first-child { padding-top: 0; }
  .__dg_toast_history_item:last-child { padding-bottom: 0; border-bottom: 0; }
  .__dg_toast_history_time {
    color: var(--__dg-faint);
    font-family: var(--__dg-mono);
    font-size: 11px;
    font-variant-numeric: tabular-nums;
  }

  /* Responsive */
  @media (max-width: 900px) {
    #__history_sidebar {
      display: none !important;
    }
    #__reopen_history_btn {
      display: none !important;
    }
    #__mobile_menu_btn {
      display: inline-flex;
    }
    body,
    body.__history_collapsed {
      padding-left: 12px !important;
    }
    body.__comments_collapsed {
      padding-right: 12px !important;
    }
    body:not(.__comments_collapsed) #__comments_sidebar {
      width: min(320px, calc(100vw - 24px));
      box-shadow: var(--__dg-shadow);
    }
    body.__comments_collapsed #__zoom_controls,
    body.__comments_collapsed #__page_breaks_controls,
    body.__comments_collapsed #__export_controls,
    body.__comments_collapsed #__reopen_comments_btn,
    body.__comments_collapsed #__wc_hud {
      right: 12px;
    }
    body:not(.__show_page_breaks) > main.document {
      max-width: 100% !important;
      padding: 1.5rem 1.25rem !important;
    }
    .__section_wc_bracket {
      display: none !important;
    }
  }

  @media (max-width: 600px) {
    #__project_bar,
    #__top_tabs {
      padding: 0 10px;
      gap: 8px;
    }
    #__project_tablist,
    #__top_tablist {
      gap: 14px;
    }
    body {
      padding-top: calc(var(--__dg-chrome-h) + 16px) !important;
      padding-left: 8px !important;
      padding-right: 8px !important;
    }
    body.__comments_collapsed {
      padding-right: 8px !important;
    }
    body:not(.__show_page_breaks) > main.document {
      padding: 1.25rem 1rem !important;
    }
    #__zoom_controls,
    #__page_breaks_controls,
    #__export_controls,
    #__reopen_comments_btn {
      display: none !important;
    }
    .__dg_spotlight_option {
      gap: 12px;
    }
    dialog.__dg_spotlight {
      inset: 60px 0 auto;
    }
    #__dg_toast_container {
      width: 100%;
      padding: 12px;
      bottom: 48px;
    }
    #__dg_toast_container.is-resting {
      max-height: 72px;
    }
    .__dg_toast {
      width: 100%;
      min-width: 0;
      max-width: none;
    }
    .__dg_toast.is-archived {
      transform: translate(8px, 32px);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
      animation-duration: 0.01ms !important;
      animation-iteration-count: 1 !important;
      transition-duration: 0.01ms !important;
      scroll-behavior: auto !important;
    }
    dialog.__dg_drawer[open] {
      animation: none;
    }
    #__dg_toast_container,
    .__dg_toast {
      animation: none;
      transition: none;
    }
  }

  @media print {
    html, html[data-theme="dark"], html.__mat_dark {
      color-scheme: light !important;
    }
    body, body.__mat_dark {
      background: #ffffff !important;
      color: #172027 !important;
      padding-top: 0 !important;
      padding-left: 0 !important;
      padding-right: 0 !important;
    }
    main.document, body.__mat_dark main.document {
      background: #ffffff !important;
      color: #172027 !important;
      box-shadow: none !important;
      border: none !important;
      zoom: 1 !important;
    }
    body.__mat_dark main.document h1,
    body.__mat_dark main.document h2,
    body.__mat_dark main.document h3,
    body.__mat_dark main.document h4,
    body.__mat_dark main.document strong {
      color: #0a0d0f !important;
    }
    body.__mat_dark main.document code,
    body.__mat_dark main.document pre {
      background: transparent !important;
      color: inherit !important;
    }
    #__project_bar,
    #__proj_preview_bar,
    #__top_tabs,
    #__material_viewer,
    #__history_sidebar,
    #__comments_sidebar,
    #__reopen_history_btn,
    #__reopen_comments_btn,
    #__selection_comment_btn,
    #__zoom_controls,
    #__page_breaks_controls,
    #__page_settings_panel,
    #__export_controls,
    #__wc_hud,
    #__paged_view,
    #__dg_tooltip,
    #__dg_toast_container,
    #__spotlight_dialog,
    #__shortcuts_dialog,
    #__confirm_delete_dialog,
    #__dg_toast_history,
    #__mobile_history_drawer,
    .__dg_sprite,
    .__page_gap,
    .__page_break_line,
    .__section_wc_bracket,
    .__section_wc_badge {
      display: none !important;
    }
    body.__paged_active > main.document {
      position: static !important;
      left: auto !important;
      visibility: visible !important;
      pointer-events: auto !important;
    }
    body.__viewing_material main {
      display: block !important;
    }
    ins.__diff_add { background: transparent !important; }
    del.__diff_del { display: none !important; }
    mark.__comment_hl {
      background: transparent !important;
      border-bottom: none !important;
      padding: 0 !important;
    }
  }
</style>

<!-- Lucide icons; ISC license in LUCIDE-LICENSE.txt. -->
<svg class="__dg_sprite" aria-hidden="true" focusable="false">
  <defs>
    <symbol id="__lucide-search" viewBox="0 0 24 24">
      <path d="m21 21-4.34-4.34"></path><circle cx="11" cy="11" r="8"></circle>
    </symbol>
    <symbol id="__lucide-sun" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="4"></circle>
      <path d="M12 2v2"></path><path d="M12 20v2"></path>
      <path d="m4.93 4.93 1.41 1.41"></path><path d="m17.66 17.66 1.41 1.41"></path>
      <path d="M2 12h2"></path><path d="M20 12h2"></path>
      <path d="m6.34 17.66-1.41 1.41"></path><path d="m19.07 4.93-1.41 1.41"></path>
    </symbol>
    <symbol id="__lucide-moon" viewBox="0 0 24 24">
      <path d="M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401"></path>
    </symbol>
    <symbol id="__lucide-monitor" viewBox="0 0 24 24">
      <rect width="20" height="14" x="2" y="3" rx="2"></rect>
      <line x1="8" x2="16" y1="21" y2="21"></line>
      <line x1="12" x2="12" y1="17" y2="21"></line>
    </symbol>
    <symbol id="__lucide-columns-2" viewBox="0 0 24 24">
      <rect width="18" height="18" x="3" y="3" rx="2"></rect>
      <path d="M12 3v18"></path>
    </symbol>
    <symbol id="__lucide-menu" viewBox="0 0 24 24">
      <path d="M4 5h16"></path><path d="M4 12h16"></path><path d="M4 19h16"></path>
    </symbol>
    <symbol id="__lucide-x" viewBox="0 0 24 24">
      <path d="M18 6 6 18"></path><path d="m6 6 12 12"></path>
    </symbol>
    <symbol id="__lucide-chevron-down" viewBox="0 0 24 24">
      <path d="m6 9 6 6 6-6"></path>
    </symbol>
    <symbol id="__lucide-chevron-left" viewBox="0 0 24 24">
      <path d="m15 18-6-6 6-6"></path>
    </symbol>
    <symbol id="__lucide-chevron-right" viewBox="0 0 24 24">
      <path d="m9 18 6-6-6-6"></path>
    </symbol>
    <symbol id="__lucide-plus" viewBox="0 0 24 24">
      <path d="M5 12h14"></path><path d="M12 5v14"></path>
    </symbol>
    <symbol id="__lucide-minus" viewBox="0 0 24 24">
      <path d="M5 12h14"></path>
    </symbol>
    <symbol id="__lucide-check" viewBox="0 0 24 24">
      <path d="M20 6 9 17l-5-5"></path>
    </symbol>
    <symbol id="__lucide-octagon-x" viewBox="0 0 24 24">
      <path d="m15 9-6 6"></path>
      <path d="M2.586 16.726A2 2 0 0 1 2 15.312V8.688a2 2 0 0 1 .586-1.414l4.688-4.688A2 2 0 0 1 8.688 2h6.624a2 2 0 0 1 1.414.586l4.688 4.688A2 2 0 0 1 22 8.688v6.624a2 2 0 0 1-.586 1.414l-4.688 4.688a2 2 0 0 1-1.414.586H8.688a2 2 0 0 1-1.414-.586z"></path>
      <path d="m9 9 6 6"></path>
    </symbol>
    <symbol id="__lucide-info" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="10"></circle><path d="M12 16v-4"></path><path d="M12 8h.01"></path>
    </symbol>
    <symbol id="__lucide-loader-circle" viewBox="0 0 24 24">
      <path d="M21 12a9 9 0 1 1-6.219-8.56"></path>
    </symbol>
    <symbol id="__lucide-settings" viewBox="0 0 24 24">
      <path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"></path>
      <circle cx="12" cy="12" r="3"></circle>
    </symbol>
    <symbol id="__lucide-history" viewBox="0 0 24 24">
      <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"></path>
      <path d="M3 3v5h5"></path><path d="M12 7v5l4 2"></path>
    </symbol>
    <symbol id="__lucide-message-square" viewBox="0 0 24 24">
      <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path>
    </symbol>
    <symbol id="__lucide-panel-left-close" viewBox="0 0 24 24">
      <rect width="18" height="18" x="3" y="3" rx="2"></rect><path d="M9 3v18"></path><path d="m16 15-3-3 3-3"></path>
    </symbol>
    <symbol id="__lucide-panel-right-close" viewBox="0 0 24 24">
      <rect width="18" height="18" x="3" y="3" rx="2"></rect><path d="M15 3v18"></path><path d="m8 9 3 3-3 3"></path>
    </symbol>
    <symbol id="__lucide-download" viewBox="0 0 24 24">
      <path d="M12 15V3"></path><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><path d="m7 10 5 5 5-5"></path>
    </symbol>
    <symbol id="__lucide-git-branch" viewBox="0 0 24 24">
      <line x1="6" x2="6" y1="3" y2="15"></line><circle cx="18" cy="6" r="3"></circle>
      <circle cx="6" cy="18" r="3"></circle><path d="M18 9a9 9 0 0 1-9 9"></path>
    </symbol>
    <symbol id="__lucide-file-text" viewBox="0 0 24 24">
      <path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"></path>
      <path d="M14 2v5a1 1 0 0 0 1 1h5"></path><path d="M10 9H8"></path><path d="M16 13H8"></path><path d="M16 17H8"></path>
    </symbol>
    <symbol id="__lucide-pen-line" viewBox="0 0 24 24">
      <path d="M13 21h8"></path>
      <path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"></path>
    </symbol>
    <symbol id="__lucide-folder" viewBox="0 0 24 24">
      <path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"></path>
    </symbol>
    <symbol id="__lucide-book-open" viewBox="0 0 24 24">
      <path d="M12 5v16"></path>
      <path d="M20.001 19A2 2 0 0 0 22 17V5a2 2 0 0 0-1.999-2L16 3.002A5 5 0 0 0 12 5a5 5 0 0 0-4-2H4a2 2 0 0 0-2 2v12a2 2 0 0 0 1.999 2H8a5 5 0 0 1 4 2 5 5 0 0 1 4-2z"></path>
    </symbol>
    <symbol id="__lucide-calendar" viewBox="0 0 24 24">
      <path d="M8 2v3"></path><path d="M16 2v3"></path><rect x="3" y="3" width="18" height="18" rx="2"></rect><path d="M3 9h18"></path>
    </symbol>
    <symbol id="__lucide-clipboard-check" viewBox="0 0 24 24">
      <rect width="8" height="4" x="8" y="2" rx="1" ry="1"></rect>
      <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"></path>
      <path d="m9 14 2 2 4-4"></path>
    </symbol>
    <symbol id="__lucide-scissors" viewBox="0 0 24 24">
      <circle cx="6" cy="6" r="3"></circle><path d="M8.12 8.12 12 12"></path>
      <path d="M20 4 8.12 15.88"></path><circle cx="6" cy="18" r="3"></circle><path d="M14.8 14.8 20 20"></path>
    </symbol>
    <symbol id="__lucide-presentation" viewBox="0 0 24 24">
      <path d="M2 3h20"></path><path d="M21 3v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V3"></path><path d="m7 21 5-5 5 5"></path>
    </symbol>
    <symbol id="__lucide-message-square-text" viewBox="0 0 24 24">
      <path d="M22 17a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 21.286V5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2z"></path>
      <path d="M7 11h10"></path><path d="M7 15h6"></path><path d="M7 7h8"></path>
    </symbol>
    <symbol id="__lucide-scroll-text" viewBox="0 0 24 24">
      <path d="M15 12h-5"></path><path d="M15 8h-5"></path>
      <path d="M19 17V5a2 2 0 0 0-2-2H4"></path>
      <path d="M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3"></path>
    </symbol>
    <symbol id="__lucide-layers" viewBox="0 0 24 24">
      <path d="M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83z"></path>
      <path d="M2 12a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 12"></path>
      <path d="M2 17a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 17"></path>
    </symbol>
    <symbol id="__lucide-file-code" viewBox="0 0 24 24">
      <path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"></path>
      <path d="M14 2v5a1 1 0 0 0 1 1h5"></path><path d="M10 12.5 8 15l2 2.5"></path><path d="m14 12.5 2 2.5-2 2.5"></path>
    </symbol>
    <symbol id="__lucide-video" viewBox="0 0 24 24">
      <path d="m16 13 5.223 3.482a.5.5 0 0 0 .777-.416V7.87a.5.5 0 0 0-.752-.432L16 10.5"></path>
      <rect x="2" y="6" width="14" height="12" rx="2"></rect>
    </symbol>
    <symbol id="__lucide-list-checks" viewBox="0 0 24 24">
      <path d="M13 5h8"></path><path d="M13 12h8"></path><path d="M13 19h8"></path>
      <path d="m3 17 2 2 4-4"></path><path d="m3 7 2 2 4-4"></path>
    </symbol>
    <symbol id="__lucide-mail" viewBox="0 0 24 24">
      <path d="m22 7-8.991 5.727a2 2 0 0 1-2.009 0L2 7"></path>
      <rect x="2" y="4" width="20" height="16" rx="2"></rect>
    </symbol>
  </defs>
</svg>

__PROJECT_BAR_HTML__
<header id="__top_tabs">
  <button type="button" id="__mobile_menu_btn" class="__dg_icon_btn" aria-label="Open edit history" aria-expanded="false" aria-controls="__mobile_history_drawer" data-dg-tooltip="Open edit history">
    <svg class="__dg_icon __dg_icon-18" aria-hidden="true" focusable="false"><use href="#__lucide-menu"></use></svg>
  </button>
  __TOP_BAR_ICON_HTML__
  <div id="__top_tablist" role="tablist" aria-label="Project views">
    <button type="button" class="top-tab active" role="tab" aria-selected="true" tabindex="0" data-tab="work">My Work</button>
    __TOP_TAB_BUTTONS__
  </div>
  __TOP_UTILITIES_HTML__
</header>

<div id="__material_viewer">
  <div id="__mat_col_divider" aria-hidden="true"></div>
</div>

<aside id="__history_sidebar" aria-label="Edit history panel">
  <div id="__history_header">
    <h3>Edit History</h3>
    <button type="button" id="__toggle_history_btn" class="__dg_icon_btn" aria-label="Hide edit history" data-dg-tooltip="Hide edit history">
      <svg class="__dg_icon" aria-hidden="true" focusable="false"><use href="#__lucide-panel-left-close"></use></svg>
    </button>
  </div>
  <div id="__diff_nav">
    <button type="button" id="__diff_prev" aria-label="Previous edit" data-dg-tooltip="Previous edit">
      <svg class="__dg_icon __dg_icon-sm" aria-hidden="true" focusable="false"><use href="#__lucide-chevron-left"></use></svg>
    </button>
    <span id="__diff_nav_label">1 / 1</span>
    <button type="button" id="__diff_next" aria-label="Next edit" data-dg-tooltip="Next edit">
      <svg class="__dg_icon __dg_icon-sm" aria-hidden="true" focusable="false"><use href="#__lucide-chevron-right"></use></svg>
    </button>
  </div>
  <nav id="__history_nav" aria-label="Edit history">
    <ul class="__hist_list">
      __SIDEBAR_ITEMS__
    </ul>
  </nav>
</aside>

<button type="button" id="__reopen_history_btn" aria-label="Show edit history">
  <svg class="__dg_icon __dg_icon-sm" aria-hidden="true" focusable="false"><use href="#__lucide-history"></use></svg>
  <span>History</span>
</button>

<aside id="__comments_sidebar" aria-label="Comments panel">
  <div id="__comments_header">
    <div id="__comments_header_top">
      <div id="__comments_header_left">
        <button type="button" id="__toggle_comments_btn" class="__dg_icon_btn" aria-label="Hide comments" data-dg-tooltip="Hide comments">
          <svg class="__dg_icon" aria-hidden="true" focusable="false"><use href="#__lucide-panel-right-close"></use></svg>
        </button>
        <h3>Comments</h3>
      </div>
      <span id="__comments_count" class="__dg_badge __dg_badge-nominal">0</span>
    </div>
    <div id="__comments_filters" role="tablist" aria-label="Filter comments">
      <button type="button" role="tab" data-filter="open" aria-selected="true" tabindex="0" class="active">Open</button>
      <button type="button" role="tab" data-filter="resolved" aria-selected="false" tabindex="-1">Resolved</button>
      <button type="button" role="tab" data-filter="all" aria-selected="false" tabindex="-1">All</button>
    </div>
    <div id="__new_comment_box" style="display:none;">
      <div id="__new_comment_quote" class="c-quote" style="display:none;"></div>
      <div class="__dg_field">
        <label class="__dg_label" for="__new_comment_author">Author</label>
        <input type="text" id="__new_comment_author" class="__dg_input" value="__DEFAULT_AUTHOR__">
      </div>
      <div class="__dg_field">
        <label class="__dg_label" for="__new_comment_text">Comment</label>
        <textarea id="__new_comment_text" class="__dg_textarea" rows="3" aria-describedby="__new_comment_error"></textarea>
        <div id="__new_comment_error" class="__dg_input_error" role="alert" hidden>Enter a comment</div>
      </div>
      <div class="c-form-btns">
        <button type="button" id="__new_comment_cancel" class="__dg_btn __dg_btn-compact __dg_btn-secondary">Cancel</button>
        <button type="button" id="__new_comment_submit" class="__dg_btn __dg_btn-compact __dg_btn-primary">Post</button>
      </div>
    </div>
  </div>
  <div id="__comments_list"></div>
</aside>

<button type="button" id="__selection_comment_btn">
  <svg class="__dg_icon __dg_icon-sm" aria-hidden="true" focusable="false"><use href="#__lucide-message-square"></use></svg>
  <span>Comment</span>
</button>

<div id="__zoom_controls" role="group" aria-label="Document zoom">
  <button type="button" data-zoom="out" aria-label="Zoom out" data-dg-tooltip="Zoom out">
    <svg class="__dg_icon __dg_icon-sm" aria-hidden="true" focusable="false"><use href="#__lucide-minus"></use></svg>
  </button>
  <button type="button" data-zoom="reset" id="__zoom_label" aria-label="Reset zoom" data-dg-tooltip="Reset zoom">100%</button>
  <button type="button" data-zoom="in" aria-label="Zoom in" data-dg-tooltip="Zoom in">
    <svg class="__dg_icon __dg_icon-sm" aria-hidden="true" focusable="false"><use href="#__lucide-plus"></use></svg>
  </button>
  <span class="__zoom_pipe __mat_only_ctrl" aria-hidden="true"></span>
  <button type="button" id="__mat_twocol_btn" class="__mat_only_ctrl" aria-pressed="false" aria-label="Double column view" data-dg-tooltip="Double column view">
    <svg class="__dg_icon __dg_icon-sm" aria-hidden="true" focusable="false"><use href="#__lucide-columns-2"></use></svg>
  </button>
</div>

<div id="__page_breaks_controls" role="group" aria-label="Page preview controls">
  <button type="button" id="__page_breaks_btn" aria-pressed="false">Pages: Off</button>
  <span class="__page_breaks_pipe" aria-hidden="true"></span>
  <button type="button" id="__page_settings_btn" aria-label="Page layout settings" aria-expanded="false" aria-controls="__page_settings_panel" data-dg-tooltip="Page layout settings">
    <svg class="__dg_icon __dg_icon-15" aria-hidden="true" focusable="false"><use href="#__lucide-settings"></use></svg>
  </button>
</div>

<div id="__page_settings_panel" role="dialog" aria-label="Page layout settings">
  <div class="__ps_header">
    <span class="__ps_title">Page Layout</span>
    <button type="button" class="__dg_btn __dg_btn-compact __dg_btn-quiet" id="__ps_reset_btn">Reset</button>
  </div>
  <div class="__ps_row">
    <label class="__dg_label" for="__ps_paper_input">Paper</label>
    <div class="__dg_combo" data-dg-combo="paper">
      <div class="__dg_combo_field">
        <input type="text" id="__ps_paper_input" class="__dg_combo_input" role="combobox" aria-autocomplete="list" aria-haspopup="listbox" aria-expanded="false" aria-controls="__ps_paper_list" autocomplete="off">
        <svg class="__dg_icon __dg_combo_chevron" aria-hidden="true" focusable="false"><use href="#__lucide-chevron-down"></use></svg>
      </div>
      <ul id="__ps_paper_list" class="__dg_combo_menu" role="listbox" aria-label="Paper size"></ul>
      <input type="hidden" id="__ps_paper" value="letter">
    </div>
  </div>
  <div class="__ps_row">
    <label class="__dg_label" for="__ps_font_input">Font</label>
    <div class="__dg_combo" data-dg-combo="font">
      <div class="__dg_combo_field">
        <input type="text" id="__ps_font_input" class="__dg_combo_input" role="combobox" aria-autocomplete="list" aria-haspopup="listbox" aria-expanded="false" aria-controls="__ps_font_list" autocomplete="off">
        <svg class="__dg_icon __dg_combo_chevron" aria-hidden="true" focusable="false"><use href="#__lucide-chevron-down"></use></svg>
      </div>
      <ul id="__ps_font_list" class="__dg_combo_menu" role="listbox" aria-label="Font family"></ul>
      <input type="hidden" id="__ps_font" value="default">
    </div>
  </div>
  <div class="__ps_row">
    <div class="__ps_label_row">
      <label class="__dg_label" for="__ps_size">Font size</label>
      <output class="__ps_val" id="__ps_size_val" for="__ps_size">Default</output>
    </div>
    <input type="range" class="__dg_range" id="__ps_size" min="8.5" max="15" step="0.5" value="12">
  </div>
  <div class="__ps_row">
    <div class="__ps_label_row">
      <label class="__dg_label" for="__ps_line">Line height</label>
      <output class="__ps_val" id="__ps_line_val" for="__ps_line">Default</output>
    </div>
    <input type="range" class="__dg_range" id="__ps_line" min="1.0" max="2.2" step="0.05" value="1.6">
  </div>
  <div class="__ps_row">
    <div class="__ps_label_row">
      <label class="__dg_label" for="__ps_margin">Margins</label>
      <output class="__ps_val" id="__ps_margin_val" for="__ps_margin">1.00 in</output>
    </div>
    <input type="range" class="__dg_range" id="__ps_margin" min="0.4" max="1.5" step="0.05" value="1.0">
  </div>
  <div id="__dg_combo_live" class="__dg_sr_only" aria-live="polite" aria-atomic="true"></div>
</div>

<div id="__export_controls" role="group" aria-label="Export options">
  <span class="__export_label">Export</span>
  <div class="__export_row">
    <button type="button" id="__export_pdf_btn" data-dg-tooltip="Export clean PDF">PDF</button>
    <span class="__export_pipe" aria-hidden="true"></span>
    <button type="button" id="__export_git_btn" data-dg-tooltip="Export Git history (.zip)">Git</button>
  </div>
</div>

<button type="button" id="__reopen_comments_btn" aria-label="Show comments">
  <svg class="__dg_icon __dg_icon-sm" aria-hidden="true" focusable="false"><use href="#__lucide-message-square"></use></svg>
  <span>Comments</span>
</button>

<div id="__wc_hud" aria-live="polite"></div>

<dialog id="__spotlight_dialog" class="__dg_dialog __dg_spotlight" aria-label="Search and commands">
  <div class="__dg_spotlight_field">
    <svg class="__dg_icon __dg_spotlight_search_icon" aria-hidden="true" focusable="false"><use href="#__lucide-search"></use></svg>
    <input type="search" id="__spotlight_input" class="__dg_spotlight_input" role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls="__spotlight_results" aria-label="Search and commands" placeholder="Search commands..." autocomplete="off">
  </div>
  <ul id="__spotlight_results" class="__dg_spotlight_results" role="listbox" aria-label="Commands"></ul>
</dialog>

<dialog id="__shortcuts_dialog" class="__dg_dialog __dg_modal __dg_shortcuts_modal" aria-labelledby="__shortcuts_title">
  <div class="__dg_modal_header">
    <h2 id="__shortcuts_title" class="__dg_modal_title">Keyboard shortcuts</h2>
    <button type="button" class="__dg_icon_btn" data-dialog-close aria-label="Close" data-dg-tooltip="Close">
      <svg class="__dg_icon" aria-hidden="true" focusable="false"><use href="#__lucide-x"></use></svg>
    </button>
  </div>
  <div class="__dg_modal_body">
    <dl id="__shortcuts_list" class="__dg_shortcut_list"></dl>
  </div>
</dialog>

<dialog id="__confirm_delete_dialog" class="__dg_dialog __dg_modal" aria-labelledby="__confirm_delete_title" aria-describedby="__confirm_delete_desc">
  <div class="__dg_modal_header">
    <h2 id="__confirm_delete_title" class="__dg_modal_title">Delete comment</h2>
    <button type="button" class="__dg_icon_btn" data-dialog-close aria-label="Close" data-dg-tooltip="Close">
      <svg class="__dg_icon" aria-hidden="true" focusable="false"><use href="#__lucide-x"></use></svg>
    </button>
  </div>
  <p id="__confirm_delete_desc" class="__dg_modal_body">This comment and all of its replies will be permanently removed from comments.json.</p>
  <div class="__dg_modal_footer">
    <button type="button" class="__dg_btn __dg_btn-secondary" data-dialog-close>Cancel</button>
    <button type="button" id="__confirm_delete_btn" class="__dg_btn __dg_btn-danger">Delete</button>
  </div>
</dialog>

<dialog id="__dg_toast_history" class="__dg_dialog __dg_modal" aria-labelledby="__toast_history_title">
  <div class="__dg_modal_header">
    <h2 id="__toast_history_title" class="__dg_modal_title">Notification history</h2>
    <button type="button" class="__dg_icon_btn" data-dialog-close aria-label="Close" data-dg-tooltip="Close">
      <svg class="__dg_icon" aria-hidden="true" focusable="false"><use href="#__lucide-x"></use></svg>
    </button>
  </div>
  <div class="__dg_modal_body">
    <ul id="__dg_toast_history_list" class="__dg_toast_history_list"></ul>
  </div>
</dialog>

<dialog id="__mobile_history_drawer" class="__dg_dialog __dg_drawer" aria-labelledby="__mobile_drawer_title">
  <div class="__dg_drawer_header">
    <h2 id="__mobile_drawer_title">Edit History</h2>
    <button type="button" class="__dg_icon_btn __dg_drawer_close" data-dialog-close aria-label="Close" data-dg-tooltip="Close">
      <svg class="__dg_icon __dg_icon-18" aria-hidden="true" focusable="false"><use href="#__lucide-x"></use></svg>
    </button>
  </div>
  <div id="__mobile_drawer_body" class="__dg_drawer_body"></div>
</dialog>

<div id="__dg_tooltip" role="tooltip" hidden></div>
<div id="__dg_toast_container" aria-live="polite" aria-relevant="additions"></div>

<script id="__live_ui_js">
(function () {
  const PROJECT_ID = __PROJECT_ID_JSON__;
  const API_BASE = __API_BASE_JSON__;
  const PROJECTS = __PROJECTS_JSON__;
  const KEY_SUFFIX = PROJECT_ID ? `_${PROJECT_ID}` : "";
  const SCROLL_KEY = `live_reload_scroll_y${KEY_SUFFIX}`;
  const FILTER_KEY = `live_comments_filter${KEY_SUFFIX}`;
  const MAT_DARK_KEY = "live_mat_dark";
  const isApple = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || "");
  const ALT_LABEL = isApple ? "\u2325" : "Alt";

  const params = new URLSearchParams(location.search);
  const saved = sessionStorage.getItem(SCROLL_KEY);
  const restoredScrollY = saved !== null ? (parseInt(saved, 10) || 0) : null;
  if (saved !== null) sessionStorage.removeItem(SCROLL_KEY);

  const PAGE_VERSION = "__PAGE_VERSION__";
  const PENDING_TOAST_KEY = "live_pending_toast";
  const es = new EventSource(`${API_BASE}/__events`);
  es.onmessage = (ev) => {
    if (ev.data && ev.data !== PAGE_VERSION) {
      sessionStorage.setItem(SCROLL_KEY, String(window.scrollY));
      location.reload();
    }
  };

  const DEFAULT_AUTHOR = __DEFAULT_AUTHOR_JSON__;
  let COMMENTS = __COMMENTS_JSON__;
  const MATERIALS = __MATERIALS_JSON__;
  let currentFilter = sessionStorage.getItem(FILTER_KEY) || "open";
  let pendingQuote = "";
  let pendingOccurrence = null;

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function iconSvg(name, cls) {
    return `<svg class="__dg_icon ${cls || ""}" aria-hidden="true" focusable="false"><use href="#__lucide-${name}"></use></svg>`;
  }

  // Toast Manager & History Dialog
  const toastContainerEl = document.getElementById("__dg_toast_container");
  const toastHistoryDialog = document.getElementById("__dg_toast_history");
  const toastHistoryListEl = document.getElementById("__dg_toast_history_list");
  const toastHistory = [];
  let lastToastTrigger = null;

  function renderToastHistory() {
    if (!toastHistoryListEl) return;
    if (!toastHistory.length) {
      toastHistoryListEl.innerHTML = `<li style="color:var(--__dg-muted);">No notifications in this session.</li>`;
      return;
    }
    toastHistoryListEl.innerHTML = toastHistory.map((item) => {
      const iconName = item.tone === "danger" ? "octagon-x" : (item.tone === "good" ? "check" : "info");
      const iconColor = item.tone === "danger" ? "var(--__dg-danger)" : (item.tone === "caution" ? "var(--__dg-caution)" : (item.tone === "good" ? "var(--__dg-good)" : "var(--__dg-muted)"));
      return `<li class="__dg_toast_history_item">
        <span style="color:${iconColor};display:inline-flex;margin-top:2px;">${iconSvg(iconName, "__dg_icon-15")}</span>
        <div style="display:grid;gap:4px;min-width:0;">
          <div style="color:var(--__dg-ink-strong);line-height:1.45;">${escapeHtml(item.message)}</div>
          <time class="__dg_toast_history_time" datetime="${escapeHtml(item.iso)}">${escapeHtml(item.local)}</time>
        </div>
      </li>`;
    }).join("");
  }

  function showToast(message, tone = "neutral") {
    const now = new Date();
    const record = {
      message: String(message || ""),
      tone,
      iso: now.toISOString(),
      local: now.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" }),
    };
    toastHistory.unshift(record);
    if (!toastContainerEl) return;
    toastContainerEl.classList.add("has-history");

    const toast = document.createElement("div");
    toast.className = "__dg_toast";
    toast.dataset.tone = tone;
    toast.setAttribute("role", tone === "danger" ? "alert" : "status");

    const mainBtn = document.createElement("button");
    mainBtn.type = "button";
    mainBtn.className = "__dg_toast_main";
    const iconName = tone === "danger" ? "octagon-x" : (tone === "good" ? "check" : "info");
    mainBtn.innerHTML = `<span class="__dg_toast_icon">${iconSvg(iconName, "__dg_icon-15")}</span><span class="__dg_toast_msg">${escapeHtml(record.message)}</span>`;
    mainBtn.addEventListener("click", () => {
      lastToastTrigger = mainBtn;
      renderToastHistory();
      openModal(toastHistoryDialog, mainBtn);
    });
    toast.appendChild(mainBtn);
    toastContainerEl.prepend(toast);

    // Keep live countdown paused on hover/focus; do not archive danger toasts
    if (tone !== "danger") {
      let remaining = 4500;
      let startTs = Date.now();
      let timerId = null;
      const scheduleArchive = () => {
        if (timerId) clearTimeout(timerId);
        startTs = Date.now();
        timerId = setTimeout(() => {
          toast.classList.add("is-archived");
          toastContainerEl.classList.add("is-resting");
        }, remaining);
      };
      const pauseArchive = () => {
        if (timerId) {
          clearTimeout(timerId);
          timerId = null;
          remaining = Math.max(400, remaining - (Date.now() - startTs));
        }
      };
      toast.addEventListener("pointerenter", pauseArchive);
      toast.addEventListener("focusin", pauseArchive);
      toast.addEventListener("pointerleave", scheduleArchive);
      toast.addEventListener("focusout", scheduleArchive);
      scheduleArchive();
    }
  }

  function setPendingToast(message, tone = "neutral") {
    try { sessionStorage.setItem(PENDING_TOAST_KEY, JSON.stringify({ message, tone })); } catch {}
  }
  function clearPendingToast() {
    try { sessionStorage.removeItem(PENDING_TOAST_KEY); } catch {}
  }
  function queueToastAcrossReload(message, tone = "neutral") {
    setPendingToast(message, tone);
    showToast(message, tone);
  }
  function flushPendingToast() {
    try {
      const raw = sessionStorage.getItem(PENDING_TOAST_KEY);
      if (!raw) return;
      sessionStorage.removeItem(PENDING_TOAST_KEY);
      const parsed = JSON.parse(raw);
      if (parsed && parsed.message) showToast(parsed.message, parsed.tone || "neutral");
    } catch {}
  }

  // Modal helpers (backdrop click & Escape focus restoration)
  const dialogInvokers = new WeakMap();
  function openModal(dialog, invoker, focusTarget) {
    if (!dialog || dialog.open) return;
    dialogInvokers.set(dialog, invoker || document.activeElement);
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    requestAnimationFrame(() => {
      const target = focusTarget || dialog.querySelector("[data-dialog-autofocus], input, textarea, button");
      if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
    });
  }
  function closeModal(dialog) {
    if (!dialog || !dialog.open) return;
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
  }
  document.querySelectorAll("dialog.__dg_dialog").forEach((dialog) => {
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog) closeModal(dialog);
    });
    dialog.addEventListener("close", () => {
      if (dialog.id === "__mobile_history_drawer") {
        document.documentElement.classList.remove("__dg_toc_open");
        const mm = document.getElementById("__mobile_menu_btn");
        if (mm) mm.setAttribute("aria-expanded", "false");
        restoreHistoryNavToDesktop();
      }
      const invoker = dialogInvokers.get(dialog);
      if (invoker && document.contains(invoker) && typeof invoker.focus === "function") {
        invoker.focus({ preventScroll: true });
      }
    });
    dialog.querySelectorAll("[data-dialog-close]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(dialog));
    });
  });

  // Tooltip Manager (design-guide Overlays §9)
  const tooltipEl = document.getElementById("__dg_tooltip");
  let tooltipTimer = null;
  let tooltipTarget = null;
  function positionTooltip() {
    if (!tooltipTarget || tooltipEl.hidden) return;
    const r = tooltipTarget.getBoundingClientRect();
    const tr = tooltipEl.getBoundingClientRect();
    const margin = 12;
    let top = r.top - tr.height - 8;
    if (top < margin) top = r.bottom + 8;
    if (top + tr.height > window.innerHeight - margin) top = Math.max(margin, window.innerHeight - tr.height - margin);
    let left = r.left + r.width / 2 - tr.width / 2;
    left = Math.min(window.innerWidth - tr.width - margin, Math.max(margin, left));
    tooltipEl.style.top = Math.round(top) + "px";
    tooltipEl.style.left = Math.round(left) + "px";
  }
  function hideTooltip() {
    if (tooltipTimer) { clearTimeout(tooltipTimer); tooltipTimer = null; }
    if (tooltipTarget) {
      tooltipTarget.removeAttribute("aria-describedby");
      tooltipTarget = null;
    }
    tooltipEl.hidden = true;
  }
  function scheduleTooltip(el) {
    const text = el && el.getAttribute("data-dg-tooltip");
    if (!text) return;
    hideTooltip();
    tooltipTarget = el;
    tooltipTimer = setTimeout(() => {
      if (tooltipTarget !== el) return;
      tooltipEl.textContent = text;
      tooltipEl.hidden = false;
      el.setAttribute("aria-describedby", "__dg_tooltip");
      positionTooltip();
    }, 150);
  }
  document.addEventListener("pointerenter", (e) => {
    const t = e.target.closest && e.target.closest("[data-dg-tooltip]");
    if (t) scheduleTooltip(t);
  }, true);
  document.addEventListener("pointerleave", (e) => {
    if (tooltipTarget && e.target === tooltipTarget) hideTooltip();
  }, true);
  document.addEventListener("focusin", (e) => {
    const t = e.target.closest && e.target.closest("[data-dg-tooltip]");
    if (t) scheduleTooltip(t);
  });
  document.addEventListener("focusout", (e) => {
    if (tooltipTarget && e.target === tooltipTarget) hideTooltip();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hideTooltip();
  });
  window.addEventListener("scroll", positionTooltip, true);
  window.addEventListener("resize", positionTooltip);

  // Mobile History Drawer (shares single nav list)
  const historyNavEl = document.getElementById("__history_nav");
  const historySidebarEl = document.getElementById("__history_sidebar");
  const mobileDrawerEl = document.getElementById("__mobile_history_drawer");
  const mobileDrawerBodyEl = document.getElementById("__mobile_drawer_body");
  const mobileMenuBtn = document.getElementById("__mobile_menu_btn");

  function restoreHistoryNavToDesktop() {
    if (historyNavEl && historySidebarEl && historyNavEl.parentElement !== historySidebarEl) {
      historySidebarEl.appendChild(historyNavEl);
    }
  }
  if (mobileMenuBtn && mobileDrawerEl) {
    mobileMenuBtn.addEventListener("click", () => {
      if (historyNavEl && mobileDrawerBodyEl) mobileDrawerBodyEl.appendChild(historyNavEl);
      document.documentElement.classList.add("__dg_toc_open");
      mobileMenuBtn.setAttribute("aria-expanded", "true");
      const current = historyNavEl && historyNavEl.querySelector("[aria-current='page']");
      openModal(mobileDrawerEl, mobileMenuBtn, current || mobileDrawerEl.querySelector("[data-dialog-close]"));
    });
  }
  window.addEventListener("resize", () => {
    if (window.innerWidth > 900 && mobileDrawerEl && mobileDrawerEl.open) {
      closeModal(mobileDrawerEl);
    }
  });

  // Comments rendering & actions
  function authorClass(c) {
    const r = (c.role || "").toLowerCase();
    const a = (c.author || "").toLowerCase();
    if (r === "agent" || a.includes("antigravity") || a.includes("assistant")) return "author-agent";
    if (r === "user" || a === DEFAULT_AUTHOR.toLowerCase()) return "author-user";
    return "author-peer";
  }

  function normalizeWithMap(raw) {
    let norm = "";
    const map = [];
    let prevSpace = false;
    for (let i = 0; i < raw.length; i++) {
      let ch = raw[i];
      if (ch === "\u2018" || ch === "\u2019") ch = "'";
      else if (ch === "\u201c" || ch === "\u201d") ch = '"';
      else if (ch === "\u00a0") ch = " ";
      if (/\s/.test(ch)) {
        if (!prevSpace && norm.length > 0) {
          norm += " ";
          map.push(i);
          prevSpace = true;
        }
      } else {
        norm += ch;
        map.push(i);
        prevSpace = false;
      }
    }
    return { norm, map };
  }

  function clearHighlights() {
    document.querySelectorAll("mark.__comment_hl").forEach((m) => {
      const parent = m.parentNode;
      while (m.firstChild) parent.insertBefore(m.firstChild, m);
      parent.removeChild(m);
      parent.normalize();
    });
  }

  function highlightQuoteInMain(comment) {
    const target = (comment.anchor !== undefined ? comment.anchor : comment.quote) || "";
    if (!target.trim()) return false;
    const main = document.querySelector("main") || document.body;
    const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue) return NodeFilter.FILTER_REJECT;
        if (node.parentElement && node.parentElement.closest("del.__diff_del")) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    const nodes = [];
    let full = "";
    let n;
    while ((n = walker.nextNode())) {
      const start = full.length;
      full += n.nodeValue;
      nodes.push({ node: n, start, end: full.length });
    }
    const { norm: normDoc, map } = normalizeWithMap(full);
    const { norm: normQuery } = normalizeWithMap(target.trim());
    if (!normQuery) return false;
    let haystack = normDoc;
    let needle = normQuery;
    let matches = [];
    let pos = 0;
    while ((pos = haystack.indexOf(needle, pos)) !== -1) {
      matches.push(pos);
      pos += Math.max(1, needle.length);
    }
    if (!matches.length) {
      haystack = normDoc.toLowerCase();
      needle = normQuery.toLowerCase();
      pos = 0;
      while ((pos = haystack.indexOf(needle, pos)) !== -1) {
        matches.push(pos);
        pos += Math.max(1, needle.length);
      }
    }
    if (!matches.length) return false;
    const desiredOcc = Number.isInteger(comment.occurrence) && comment.occurrence >= 0 ? comment.occurrence : 0;
    const idx = desiredOcc < matches.length ? matches[desiredOcc] : matches[0];
    const rawStart = map[idx];
    const rawEnd = (idx + normQuery.length < map.length) ? map[idx + normQuery.length] : full.length;
    const slices = [];
    for (const item of nodes) {
      if (item.end <= rawStart || item.start >= rawEnd) continue;
      const s = Math.max(0, rawStart - item.start);
      const e = Math.min(item.node.nodeValue.length, rawEnd - item.start);
      if (e > s) slices.push({ node: item.node, s, e });
    }
    if (!slices.length) return false;
    const cls = ["__comment_hl", authorClass(comment)];
    if (comment.resolved) cls.push("resolved");
    for (let i = slices.length - 1; i >= 0; i--) {
      const { node, s, e } = slices[i];
      const range = document.createRange();
      range.setStart(node, s);
      range.setEnd(node, e);
      const mark = document.createElement("mark");
      mark.className = cls.join(" ");
      mark.dataset.commentId = comment.id;
      mark.title = `${comment.author}: ${comment.content}`;
      range.surroundContents(mark);
    }
    return true;
  }

  function setActiveComment(id, scrollDoc, scrollCard) {
    document.querySelectorAll(".c-card.active").forEach((el) => el.classList.remove("active"));
    document.querySelectorAll("mark.__comment_hl.active").forEach((el) => el.classList.remove("active"));
    const card = document.querySelector(`.c-card[data-comment-id="${CSS.escape(id)}"]`);
    if (card) {
      card.classList.add("active");
      if (scrollCard) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
    const isPaged = document.body.classList.contains("__paged_active");
    const pv = document.getElementById("__paged_view");
    let marks = [];
    let scrollTarget = null;
    if (isPaged && pv) {
      marks = Array.from(pv.querySelectorAll(`mark.__comment_hl[data-comment-id="${CSS.escape(id)}"]`));
      for (const m of marks) {
        const vp = m.closest(".__page_viewport");
        if (!vp) continue;
        const mr = m.getBoundingClientRect();
        const vr = vp.getBoundingClientRect();
        if (mr.bottom > vr.top + 1 && mr.top < vr.bottom - 1) {
          scrollTarget = m;
          break;
        }
      }
      if (!scrollTarget && marks.length) scrollTarget = marks[0];
    } else {
      marks = Array.from(document.querySelectorAll(`mark.__comment_hl[data-comment-id="${CSS.escape(id)}"]`));
      if (marks.length) scrollTarget = marks[0];
    }
    if (marks.length) {
      marks.forEach((m) => m.classList.add("active"));
      if (scrollDoc && scrollTarget) scrollTarget.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  const commentFiltersEl = document.getElementById("__comments_filters");
  function syncFilterTabs() {
    if (!commentFiltersEl) return;
    Array.from(commentFiltersEl.querySelectorAll("button[role='tab']")).forEach((b) => {
      const active = b.dataset.filter === currentFilter;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
      b.setAttribute("tabindex", active ? "0" : "-1");
    });
  }
  if (commentFiltersEl) {
    commentFiltersEl.addEventListener("keydown", (e) => {
      const tabs = Array.from(commentFiltersEl.querySelectorAll("button[role='tab']"));
      const idx = tabs.indexOf(document.activeElement);
      if (idx === -1) return;
      let next = idx;
      if (e.key === "ArrowRight") next = (idx + 1) % tabs.length;
      else if (e.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
      else if (e.key === "Home") next = 0;
      else if (e.key === "End") next = tabs.length - 1;
      else return;
      e.preventDefault();
      currentFilter = tabs[next].dataset.filter;
      sessionStorage.setItem(FILTER_KEY, currentFilter);
      renderComments();
      tabs[next].focus();
    });
  }

  function renderComments() {
    clearHighlights();
    const listEl = document.getElementById("__comments_list");
    const countEl = document.getElementById("__comments_count");
    const openCount = COMMENTS.filter((c) => !c.resolved).length;
    countEl.textContent = `${openCount} / ${COMMENTS.length}`;
    syncFilterTabs();

    const visible = COMMENTS.filter((c) => {
      if (currentFilter === "open") return !c.resolved;
      if (currentFilter === "resolved") return !!c.resolved;
      return true;
    });

    for (const c of visible) highlightQuoteInMain(c);
    if (document.body.classList.contains("__show_page_breaks") && typeof renderPageBreaks === "function") {
      try { renderPageBreaks(); } catch (e) {}
    }

    if (!visible.length) {
      listEl.innerHTML = `<div class="c-empty">No ${currentFilter} comments.</div>`;
      return;
    }

    listEl.innerHTML = visible.map((c) => {
      const aCls = authorClass(c);
      const rCls = c.resolved ? "resolved" : "";
      const statusBadge = c.resolved ? `<span class="__dg_badge __dg_badge-nominal">Resolved</span>` : "";
      const quoteHtml = c.quote ? `<div class="c-quote">&ldquo;${escapeHtml(c.quote)}&rdquo;</div>` : "";
      const noteHtml = c.note ? `<div class="c-note">${escapeHtml(c.note)}</div>` : "";
      const repliesHtml = (c.replies && c.replies.length)
        ? `<div class="c-replies">${c.replies.map((r) => `
            <div class="c-reply">
              <div class="c-reply-author">${escapeHtml(r.author)}</div>
              <div class="c-body">${escapeHtml(r.content)}</div>
            </div>`).join("")}</div>`
        : "";
      const replyInputId = `reply-input-${escapeHtml(c.id)}`;
      const replyErrId = `reply-err-${escapeHtml(c.id)}`;
      return `
        <div class="c-card ${aCls} ${rCls}" data-comment-id="${escapeHtml(c.id)}">
          <div class="c-meta">
            <span class="c-author">${escapeHtml(c.author)}</span>
            ${statusBadge}
          </div>
          ${quoteHtml}
          ${noteHtml}
          <div class="c-body">${escapeHtml(c.content)}</div>
          ${repliesHtml}
          <div class="c-actions">
            <button type="button" class="__dg_btn __dg_btn-compact __dg_btn-quiet" data-action="reply" data-id="${escapeHtml(c.id)}">Reply</button>
            <button type="button" class="__dg_btn __dg_btn-compact __dg_btn-secondary" data-action="resolve" data-id="${escapeHtml(c.id)}">${c.resolved ? "Reopen" : "Resolve"}</button>
            <button type="button" class="__dg_btn __dg_btn-compact __dg_btn-danger" data-action="delete" data-id="${escapeHtml(c.id)}">Delete</button>
          </div>
          <div class="c-reply-form" data-reply-box="${escapeHtml(c.id)}" style="display:none;">
            <div class="__dg_field">
              <label class="__dg_label" for="${replyInputId}">Reply</label>
              <textarea id="${replyInputId}" class="__dg_textarea" rows="2" aria-describedby="${replyErrId}"></textarea>
              <div id="${replyErrId}" class="__dg_input_error" role="alert" hidden>Enter a reply</div>
            </div>
            <div class="c-form-btns">
              <button type="button" class="__dg_btn __dg_btn-compact __dg_btn-secondary" data-action="cancel-reply" data-id="${escapeHtml(c.id)}">Cancel</button>
              <button type="button" class="__dg_btn __dg_btn-compact __dg_btn-primary" data-action="send-reply" data-id="${escapeHtml(c.id)}">Post reply</button>
            </div>
          </div>
        </div>`;
    }).join("");
  }

  document.addEventListener("click", (e) => {
    const mark = e.target.closest("mark.__comment_hl");
    if (mark) {
      e.stopPropagation();
      setActiveComment(mark.dataset.commentId, false, true);
    }
  });

  // Delete confirmation modal
  const confirmDeleteDialog = document.getElementById("__confirm_delete_dialog");
  const confirmDeleteBtn = document.getElementById("__confirm_delete_btn");
  let pendingDeleteId = null;
  if (confirmDeleteBtn) {
    confirmDeleteBtn.addEventListener("click", async () => {
      if (!pendingDeleteId) return;
      const cid = pendingDeleteId;
      pendingDeleteId = null;
      setPendingToast("Comment deleted", "good");
      const resp = await fetch(`${API_BASE}/__comments/${encodeURIComponent(cid)}`, { method: "DELETE" });
      closeModal(confirmDeleteDialog);
      if (resp.ok) {
        COMMENTS = await resp.json();
        renderComments();
        queueToastAcrossReload("Comment deleted", "good");
      } else {
        clearPendingToast();
        showToast("Could not delete comment", "danger");
      }
    });
  }

  document.getElementById("__comments_sidebar").addEventListener("input", (e) => {
    const ta = e.target.closest("textarea");
    if (!ta) return;
    ta.removeAttribute("aria-invalid");
    const errId = ta.getAttribute("aria-describedby");
    if (errId) {
      const errEl = document.getElementById(errId);
      if (errEl) errEl.hidden = true;
    }
  });

  document.getElementById("__comments_sidebar").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey)) return;
    const ta = e.target.closest("textarea");
    if (!ta) return;
    e.preventDefault();
    if (ta.id === "__new_comment_text") {
      document.getElementById("__new_comment_submit").click();
      return;
    }
    const replyForm = ta.closest(".c-reply-form");
    if (replyForm) {
      const btn = replyForm.querySelector('button[data-action="send-reply"]');
      if (btn) btn.click();
    }
  });

  document.getElementById("__comments_sidebar").addEventListener("click", async (e) => {
    const filterBtn = e.target.closest("#__comments_filters button");
    if (filterBtn) {
      currentFilter = filterBtn.dataset.filter;
      sessionStorage.setItem(FILTER_KEY, currentFilter);
      renderComments();
      return;
    }
    const actionBtn = e.target.closest("button[data-action]");
    if (actionBtn) {
      e.stopPropagation();
      const id = actionBtn.dataset.id;
      const act = actionBtn.dataset.action;
      if (act === "reply") {
        const box = document.querySelector(`.c-reply-form[data-reply-box="${CSS.escape(id)}"]`);
        if (box) {
          const open = box.style.display === "none";
          box.style.display = open ? "block" : "none";
          if (open) box.querySelector("textarea").focus();
        }
      } else if (act === "cancel-reply") {
        const box = document.querySelector(`.c-reply-form[data-reply-box="${CSS.escape(id)}"]`);
        if (box) box.style.display = "none";
      } else if (act === "send-reply") {
        const box = document.querySelector(`.c-reply-form[data-reply-box="${CSS.escape(id)}"]`);
        const ta = box.querySelector("textarea");
        const text = ta.value.trim();
        if (!text) {
          ta.setAttribute("aria-invalid", "true");
          const errEl = document.getElementById(ta.getAttribute("aria-describedby"));
          if (errEl) errEl.hidden = false;
          ta.focus();
          return;
        }
        setPendingToast("Reply posted", "good");
        const resp = await fetch(`${API_BASE}/__comments/${encodeURIComponent(id)}/reply`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ author: DEFAULT_AUTHOR, content: text }),
        });
        if (resp.ok) {
          COMMENTS = await resp.json();
          renderComments();
          queueToastAcrossReload("Reply posted", "good");
        } else {
          clearPendingToast();
          showToast("Could not post reply", "danger");
        }
      } else if (act === "resolve") {
        const existing = COMMENTS.find((c) => c.id === id);
        const msg = existing && existing.resolved ? "Comment reopened" : "Comment resolved";
        setPendingToast(msg, "good");
        const resp = await fetch(`${API_BASE}/__comments/${encodeURIComponent(id)}/resolve`, { method: "POST" });
        if (resp.ok) {
          COMMENTS = await resp.json();
          renderComments();
          queueToastAcrossReload(msg, "good");
        } else {
          clearPendingToast();
          showToast("Could not update comment", "danger");
        }
      } else if (act === "delete") {
        pendingDeleteId = id;
        openModal(confirmDeleteDialog, actionBtn, confirmDeleteDialog.querySelector("[data-dialog-close]"));
      }
      return;
    }
    const card = e.target.closest(".c-card");
    if (card && !e.target.closest(".c-reply-form")) {
      setActiveComment(card.dataset.commentId, true, false);
    }
  });

  // New comment composer
  const newBox = document.getElementById("__new_comment_box");
  const newQuoteEl = document.getElementById("__new_comment_quote");
  const newAuthorEl = document.getElementById("__new_comment_author");
  const newTextEl = document.getElementById("__new_comment_text");
  const newErrEl = document.getElementById("__new_comment_error");
  const selBtn = document.getElementById("__selection_comment_btn");

  function openNewComment(quote, occurrence) {
    pendingQuote = (quote || "").trim();
    pendingOccurrence = Number.isInteger(occurrence) && occurrence >= 0 ? occurrence : null;
    if (pendingQuote) {
      newQuoteEl.textContent = `\u201c${pendingQuote}\u201d`;
      newQuoteEl.style.display = "block";
    } else {
      newQuoteEl.style.display = "none";
    }
    newTextEl.removeAttribute("aria-invalid");
    if (newErrEl) newErrEl.hidden = true;
    newBox.style.display = "block";
    newTextEl.value = "";
    newTextEl.focus();
    selBtn.style.display = "none";
  }

  document.getElementById("__new_comment_cancel").addEventListener("click", () => {
    newBox.style.display = "none";
    pendingQuote = "";
    pendingOccurrence = null;
  });
  document.getElementById("__new_comment_submit").addEventListener("click", async () => {
    const content = newTextEl.value.trim();
    if (!content) {
      newTextEl.setAttribute("aria-invalid", "true");
      if (newErrEl) newErrEl.hidden = false;
      newTextEl.focus();
      return;
    }
    if (!pendingQuote) return;
    const author = newAuthorEl.value.trim() || DEFAULT_AUTHOR;
    const payload = {
      author,
      role: author.toLowerCase() === DEFAULT_AUTHOR.toLowerCase() ? "user" : "reviewer",
      quote: pendingQuote,
      anchor: pendingQuote,
      content,
    };
    if (Number.isInteger(pendingOccurrence) && pendingOccurrence >= 0) {
      payload.occurrence = pendingOccurrence;
    }
    setPendingToast("Comment posted", "good");
    const resp = await fetch(`${API_BASE}/__comments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (resp.ok) {
      COMMENTS = await resp.json();
      newBox.style.display = "none";
      pendingQuote = "";
      pendingOccurrence = null;
      if (currentFilter === "resolved") currentFilter = "open";
      renderComments();
      queueToastAcrossReload("Comment posted", "good");
    } else {
      clearPendingToast();
      showToast("Could not post comment", "danger");
    }
  });

  document.addEventListener("mouseup", (e) => {
    if (
      e.target.closest("#__comments_sidebar") ||
      e.target.closest("#__history_sidebar") ||
      e.target.closest("#__project_bar") ||
      e.target.closest("#__top_tabs") ||
      e.target.closest("dialog") ||
      e.target === selBtn ||
      selBtn.contains(e.target)
    ) {
      return;
    }
    const sel = window.getSelection();
    const text = sel ? sel.toString().trim() : "";
    const main = document.querySelector("body > main.document") || document.querySelector("main") || document.body;
    const pv = document.getElementById("__paged_view");
    const range = sel && sel.rangeCount > 0 ? sel.getRangeAt(0) : null;
    const anc = range ? range.commonAncestorContainer : null;
    const inMain = anc && main.contains(anc);
    const inPaged = anc && pv && pv.contains(anc);
    if (text.length >= 2 && range && (inMain || inPaged)) {
      const rect = range.getBoundingClientRect();
      const minLeft = document.body.classList.contains("__history_collapsed") || window.innerWidth <= 900 ? 16 : 244;
      const maxRight = document.body.classList.contains("__comments_collapsed") ? window.innerWidth - 120 : window.innerWidth - 460;
      const chromeH = (document.getElementById("__project_bar")?.offsetHeight || 0) + (document.getElementById("__top_tabs")?.offsetHeight || 48);
      selBtn.style.left = Math.min(maxRight, Math.max(minLeft, rect.right - 20)) + "px";
      selBtn.style.top = Math.max(chromeH + 6, rect.top - 40) + "px";
      selBtn.style.display = "inline-flex";
      selBtn.dataset.quote = text;
      let occ = 0;
      try {
        const cloneRoot = (inPaged && anc.nodeType === 1 ? anc.closest(".__page_clone") : null)
          || (inPaged && anc.parentElement ? anc.parentElement.closest(".__page_clone") : null)
          || main;
        const preRange = document.createRange();
        preRange.selectNodeContents(cloneRoot);
        preRange.setEnd(range.startContainer, range.startOffset);
        const walker = document.createTreeWalker(cloneRoot, NodeFilter.SHOW_TEXT, {
          acceptNode(node) {
            if (!node.nodeValue) return NodeFilter.FILTER_REJECT;
            if (node.parentElement && node.parentElement.closest("del.__diff_del")) return NodeFilter.FILTER_REJECT;
            return NodeFilter.FILTER_ACCEPT;
          },
        });
        let prefixRaw = "";
        let n;
        while ((n = walker.nextNode())) {
          if (n === range.startContainer) {
            prefixRaw += n.nodeValue.slice(0, range.startOffset);
            break;
          }
          if (range.startContainer.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_PRECEDING) {
            prefixRaw += n.nodeValue;
          }
        }
        const { norm: normPre } = normalizeWithMap(prefixRaw);
        const { norm: normQ } = normalizeWithMap(text);
        if (normQ) {
          let p = 0;
          while ((p = normPre.indexOf(normQ, p)) !== -1) {
            occ += 1;
            p += Math.max(1, normQ.length);
          }
        }
      } catch (err) {}
      selBtn.dataset.occurrence = String(occ);
    } else {
      selBtn.style.display = "none";
    }
  });

  selBtn.addEventListener("mousedown", (e) => e.preventDefault());
  selBtn.addEventListener("click", () => {
    if (document.body.classList.contains("__comments_collapsed")) setCommentsCollapsed(false);
    const parsedOcc = parseInt(selBtn.dataset.occurrence || "0", 10);
    openNewComment(selBtn.dataset.quote || "", Number.isNaN(parsedOcc) ? 0 : parsedOcc);
  });

  // Project Switcher Bar & Hover Resource Preview (multi-project mode)
  const projectTablistEl = document.getElementById("__project_tablist");
  const projectBarEl = document.getElementById("__project_bar");
  const projPreviewBarEl = document.getElementById("__proj_preview_bar");
  const projPreviewLabelEl = document.getElementById("__proj_preview_label");
  const projPreviewListEl = document.getElementById("__proj_preview_list");
  if (projectTablistEl) {
    const activateProjectTab = (btn) => {
      if (!btn || btn.dataset.project === PROJECT_ID) return;
      if (btn.dataset.url) window.location.href = btn.dataset.url;
    };
    projectTablistEl.addEventListener("click", (e) => {
      const btn = e.target.closest("button.proj-tab");
      if (btn) activateProjectTab(btn);
    });
    projectTablistEl.addEventListener("keydown", (e) => {
      const tabs = Array.from(projectTablistEl.querySelectorAll("button.proj-tab"));
      const idx = tabs.indexOf(document.activeElement);
      if (idx === -1) return;
      let next = idx;
      if (e.key === "ArrowRight") next = (idx + 1) % tabs.length;
      else if (e.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
      else if (e.key === "Home") next = 0;
      else if (e.key === "End") next = tabs.length - 1;
      else if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        activateProjectTab(tabs[idx]);
        return;
      } else return;
      e.preventDefault();
      tabs[next].focus();
    });

    if (projPreviewBarEl && projPreviewLabelEl && projPreviewListEl) {
      let openTimer = null;
      let closeTimer = null;
      let previewedPid = null;

      const hidePreview = () => {
        if (openTimer) { clearTimeout(openTimer); openTimer = null; }
        if (closeTimer) { clearTimeout(closeTimer); closeTimer = null; }
        previewedPid = null;
        projPreviewBarEl.classList.remove("open");
        projPreviewBarEl.setAttribute("aria-hidden", "true");
        projectTablistEl.querySelectorAll("button.proj-tab.previewing").forEach((b) => b.classList.remove("previewing"));
      };

      const scheduleHide = () => {
        if (openTimer) { clearTimeout(openTimer); openTimer = null; }
        if (closeTimer) clearTimeout(closeTimer);
        closeTimer = setTimeout(hidePreview, 180);
      };

      const showPreviewFor = (pid) => {
        const proj = PROJECTS.find((p) => p.id === pid);
        if (!proj || proj.id === PROJECT_ID) {
          hidePreview();
          return;
        }
        if (closeTimer) { clearTimeout(closeTimer); closeTimer = null; }
        previewedPid = proj.id;
        projectTablistEl.querySelectorAll("button.proj-tab").forEach((b) => {
          b.classList.toggle("previewing", b.dataset.project === proj.id);
        });
        projPreviewLabelEl.textContent = proj.title;
        const base = proj.url || `/p/${encodeURIComponent(proj.id)}/`;
        const links = [
          `<a class="preview-tab is-work" href="${escapeHtml(base)}?tab=work">My Work</a>`,
          ...(proj.materials || []).map((m) =>
            `<a class="preview-tab" href="${escapeHtml(base)}?tab=${encodeURIComponent(m.id)}">${escapeHtml(m.title)}</a>`
          ),
        ];
        projPreviewListEl.innerHTML = links.join("");
        projPreviewBarEl.setAttribute("aria-label", `${proj.title} resources`);
        projPreviewBarEl.setAttribute("aria-hidden", "false");
        projPreviewBarEl.classList.add("open");
      };

      projectTablistEl.querySelectorAll("button.proj-tab").forEach((btn) => {
        btn.addEventListener("pointerenter", () => {
          const pid = btn.dataset.project;
          if (!pid || pid === PROJECT_ID) {
            hidePreview();
            return;
          }
          if (closeTimer) { clearTimeout(closeTimer); closeTimer = null; }
          if (openTimer) clearTimeout(openTimer);
          if (previewedPid && previewedPid !== pid) {
            showPreviewFor(pid);
          } else {
            openTimer = setTimeout(() => showPreviewFor(pid), 60);
          }
        });
        btn.addEventListener("pointerleave", scheduleHide);
      });

      projPreviewBarEl.addEventListener("pointerenter", () => {
        if (closeTimer) { clearTimeout(closeTimer); closeTimer = null; }
      });
      projPreviewBarEl.addEventListener("pointerleave", scheduleHide);
      if (projectBarEl) {
        projectBarEl.addEventListener("pointerleave", (e) => {
          if (e.relatedTarget && projPreviewBarEl.contains(e.relatedTarget)) return;
          scheduleHide();
        });
      }
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && previewedPid) hidePreview();
      });
    }
  }

  // Top Tabs (design-guide Overlays §10)
  const TAB_KEY = `live_active_tab${KEY_SUFFIX}`;
  const MAT_ZOOM_KEY = "live_mat_zoom";
  const MAT_TWOCOL_KEY = "live_mat_twocol";
  const topTabsEl = document.getElementById("__top_tabs");
  const topTablistEl = document.getElementById("__top_tablist");
  const materialViewerEl = document.getElementById("__material_viewer");
  const materialFrames = {};
  const materialFramesRight = {};
  const matSyncState = {};
  const zoomControlsEl = document.getElementById("__zoom_controls");
  const zoomLabelEl = document.getElementById("__zoom_label");
  const matTwoColBtn = document.getElementById("__mat_twocol_btn");
  const ZOOM_KEY = "live_doc_zoom";
  const docMainEl = document.querySelector("main") || document.body;
  let currentZoom = parseInt(sessionStorage.getItem(ZOOM_KEY) || "100", 10);
  if (Number.isNaN(currentZoom) || currentZoom < 60 || currentZoom > 160) currentZoom = 100;
  let matZoom = parseInt(localStorage.getItem(MAT_ZOOM_KEY) || "100", 10);
  if (Number.isNaN(matZoom) || matZoom < 60 || matZoom > 200) matZoom = 100;
  let matTwoCol = localStorage.getItem(MAT_TWOCOL_KEY) === "1";
  let activeMaterialId = null;

  function isViewingNonPdfMaterial() {
    return document.body.classList.contains("__viewing_material") && !document.body.classList.contains("__viewing_pdf");
  }
  function applyMatZoomToFrame(frame) {
    if (!frame || frame.classList.contains("__pdf_viewer_frame")) return;
    try {
      const root = frame.contentDocument && frame.contentDocument.documentElement;
      if (root) root.style.zoom = matZoom === 100 ? "" : (matZoom / 100).toFixed(2);
    } catch (e) {}
  }
  function getMatPageStep(frame) {
    try {
      const win = frame && frame.contentWindow;
      const doc = frame && frame.contentDocument;
      if (!win || !doc) return 600;
      const de = doc.documentElement;
      const h = de ? de.clientHeight : win.innerHeight;
      return Math.max(100, (h || win.innerHeight || 600) - 24);
    } catch (e) {
      return 600;
    }
  }
  function getMatMaxScroll(frame) {
    try {
      const win = frame && frame.contentWindow;
      const doc = frame && frame.contentDocument;
      if (!win || !doc) return 0;
      const de = doc.documentElement;
      const sh = Math.max(de ? de.scrollHeight : 0, doc.body ? doc.body.scrollHeight : 0);
      const ch = (de ? de.clientHeight : 0) || win.innerHeight || 0;
      return Math.max(0, sh - ch);
    } catch (e) {
      return 0;
    }
  }
  function getMatSyncEntry(matId) {
    if (!matSyncState[matId]) {
      matSyncState[matId] = { src: null, timer: null, wins: new WeakSet() };
    }
    return matSyncState[matId];
  }
  function markMatSyncSource(entry, side) {
    entry.src = side;
    if (entry.timer) clearTimeout(entry.timer);
    entry.timer = setTimeout(() => {
      entry.src = null;
      entry.timer = null;
    }, 50);
  }
  function syncRightFromLeft(matId) {
    const f1 = materialFrames[matId];
    const f2 = materialFramesRight[matId];
    if (!f1 || !f2) return;
    try {
      const w1 = f1.contentWindow;
      const w2 = f2.contentWindow;
      if (!w1 || !w2) return;
      const target = Math.min(getMatMaxScroll(f2), Math.max(0, w1.scrollY + getMatPageStep(f1)));
      const entry = getMatSyncEntry(matId);
      if (entry.src !== "right") {
        markMatSyncSource(entry, "left");
      }
      w2.scrollTo(w2.scrollX || 0, target);
    } catch (e) {}
  }
  function syncLeftFromRight(matId) {
    const f1 = materialFrames[matId];
    const f2 = materialFramesRight[matId];
    if (!f1 || !f2) return;
    try {
      const w1 = f1.contentWindow;
      const w2 = f2.contentWindow;
      if (!w1 || !w2) return;
      const target = Math.min(getMatMaxScroll(f1), Math.max(0, w2.scrollY - getMatPageStep(f1)));
      const entry = getMatSyncEntry(matId);
      if (entry.src !== "left") {
        markMatSyncSource(entry, "right");
      }
      w1.scrollTo(w1.scrollX || 0, target);
    } catch (e) {}
  }
  function attachTwoColSync(matId, frame1, frame2) {
    if (!frame1 || !frame2) return;
    const entry = getMatSyncEntry(matId);
    try {
      const w1 = frame1.contentWindow;
      if (w1 && !entry.wins.has(w1)) {
        entry.wins.add(w1);
        w1.addEventListener("scroll", () => {
          if (!matTwoCol || activeMaterialId !== matId) return;
          if (entry.src === "right") return;
          markMatSyncSource(entry, "left");
          syncRightFromLeft(matId);
        }, { passive: true });
      }
    } catch (e) {}
    try {
      const w2 = frame2.contentWindow;
      if (w2 && !entry.wins.has(w2)) {
        entry.wins.add(w2);
        w2.addEventListener("scroll", () => {
          if (!matTwoCol || activeMaterialId !== matId) return;
          if (entry.src === "left") return;
          markMatSyncSource(entry, "right");
          syncLeftFromRight(matId);
        }, { passive: true });
      }
    } catch (e) {}
  }
  function ensureRightFrame(mat) {
    if (!mat) return null;
    const isPdf = /\.pdf(?:$|[?#])/i.test(mat.url || "");
    if (isPdf) return null;
    let frame2 = materialFramesRight[mat.id];
    if (!frame2) {
      frame2 = document.createElement("iframe");
      frame2.className = "__mat_frame_right";
      frame2.title = (mat.title || "Reference material") + " (next page)";
      frame2.addEventListener("load", () => {
        applyMatZoomToFrame(frame2);
        attachTwoColSync(mat.id, materialFrames[mat.id], frame2);
        if (matTwoCol && activeMaterialId === mat.id) {
          syncRightFromLeft(mat.id);
          requestAnimationFrame(() => {
            if (matTwoCol && activeMaterialId === mat.id) syncRightFromLeft(mat.id);
          });
        }
      });
      frame2.src = mat.url;
      materialViewerEl.appendChild(frame2);
      materialFramesRight[mat.id] = frame2;
    }
    return frame2;
  }
  function applyTwoColState() {
    const canTwoCol = isViewingNonPdfMaterial() && !!activeMaterialId;
    const activeTwoCol = matTwoCol && canTwoCol;
    document.body.classList.toggle("__mat_two_col", activeTwoCol);
    if (matTwoColBtn) {
      matTwoColBtn.classList.toggle("active", matTwoCol);
      matTwoColBtn.setAttribute("aria-pressed", matTwoCol ? "true" : "false");
    }
    Object.values(materialFramesRight).forEach((f) => f.classList.remove("active"));
    if (activeTwoCol) {
      const mat = MATERIALS.find((m) => m.id === activeMaterialId);
      const frame1 = materialFrames[activeMaterialId];
      const frame2 = ensureRightFrame(mat);
      if (frame1 && frame2) {
        frame2.classList.add("active");
        applyMatZoomToFrame(frame2);
        attachTwoColSync(activeMaterialId, frame1, frame2);
        syncRightFromLeft(activeMaterialId);
        requestAnimationFrame(() => {
          if (matTwoCol && activeMaterialId === (mat && mat.id)) syncRightFromLeft(activeMaterialId);
        });
      }
    }
  }
  function syncZoomControlsDisplay() {
    if (zoomLabelEl) zoomLabelEl.textContent = (isViewingNonPdfMaterial() ? matZoom : currentZoom) + "%";
  }
  function applyMatZoom(pct) {
    matZoom = Math.min(200, Math.max(60, pct));
    localStorage.setItem(MAT_ZOOM_KEY, String(matZoom));
    Object.values(materialFrames).forEach(applyMatZoomToFrame);
    Object.values(materialFramesRight).forEach(applyMatZoomToFrame);
    if (isViewingNonPdfMaterial() && zoomLabelEl) zoomLabelEl.textContent = matZoom + "%";
    if (matTwoCol && isViewingNonPdfMaterial() && activeMaterialId) {
      syncRightFromLeft(activeMaterialId);
      requestAnimationFrame(() => {
        if (matTwoCol && isViewingNonPdfMaterial() && activeMaterialId) syncRightFromLeft(activeMaterialId);
      });
    }
  }
  if (matTwoColBtn) {
    matTwoColBtn.addEventListener("click", () => {
      matTwoCol = !matTwoCol;
      localStorage.setItem(MAT_TWOCOL_KEY, matTwoCol ? "1" : "0");
      applyTwoColState();
    });
  }
  window.addEventListener("resize", () => {
    if (matTwoCol && isViewingNonPdfMaterial() && activeMaterialId) {
      syncRightFromLeft(activeMaterialId);
    }
  });

  function switchTab(tabId) {
    const tabButtons = Array.from(topTablistEl.querySelectorAll("button.top-tab"));
    const mat = MATERIALS.find((m) => m.id === tabId);
    const activeId = mat ? mat.id : "work";
    activeMaterialId = mat ? mat.id : null;
    sessionStorage.setItem(TAB_KEY, activeId);
    tabButtons.forEach((btn) => {
      const isAct = btn.dataset.tab === activeId;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-selected", isAct ? "true" : "false");
      btn.setAttribute("tabindex", isAct ? "0" : "-1");
    });
    if (mat) {
      let frame = materialFrames[mat.id];
      if (!frame) {
        const isPdf = /\.pdf(?:$|[?#])/i.test(mat.url || "");
        frame = document.createElement("iframe");
        frame.className = isPdf ? "__mat_frame __pdf_viewer_frame" : "__mat_frame";
        frame.title = mat.title || "Reference material";
        if (!isPdf) {
          frame.addEventListener("load", () => {
            applyMatZoomToFrame(frame);
            if (materialFramesRight[mat.id]) {
              attachTwoColSync(mat.id, frame, materialFramesRight[mat.id]);
            }
          });
        }
        frame.src = isPdf ? `${API_BASE}/__pdf_viewer?src=` + encodeURIComponent(mat.url) : mat.url;
        materialViewerEl.appendChild(frame);
        materialFrames[mat.id] = frame;
      }
      Object.values(materialFrames).forEach((f) => f.classList.remove("active"));
      frame.classList.add("active");
      const isPdf = frame.classList.contains("__pdf_viewer_frame");
      document.body.classList.add("__viewing_material");
      document.body.classList.toggle("__viewing_pdf", isPdf);
      if (!isPdf) applyMatZoomToFrame(frame);
    } else {
      document.body.classList.remove("__viewing_material");
      document.body.classList.remove("__viewing_pdf");
    }
    applyTwoColState();
    syncZoomControlsDisplay();
    syncZoomOverflow(document.body.classList.contains("__show_page_breaks"), computePagedZoom());
  }

  topTablistEl.addEventListener("click", (e) => {
    const btn = e.target.closest("button.top-tab");
    if (btn) switchTab(btn.dataset.tab);
  });
  topTablistEl.addEventListener("keydown", (e) => {
    const tabs = Array.from(topTablistEl.querySelectorAll("button.top-tab"));
    const idx = tabs.indexOf(document.activeElement);
    if (idx === -1) return;
    let next = idx;
    if (e.key === "ArrowRight") next = (idx + 1) % tabs.length;
    else if (e.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = tabs.length - 1;
    else return;
    e.preventDefault();
    switchTab(tabs[next].dataset.tab);
    tabs[next].focus();
  });

  // Theme Cycle (transparent icon-only Lucide Sun / Moon / Monitor showing current mode)
  const THEME_MODES = ["light", "dark", "device"];
  const THEME_META = {
    light: { icon: "sun", label: "Theme: Light (click for Dark)" },
    dark: { icon: "moon", label: "Theme: Dark (click for Device)" },
    device: { icon: "monitor", label: "Theme: Device (click for Light)" },
  };
  const matDarkBtn = document.getElementById("__mat_dark_btn");
  const prefersDarkQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  let currentThemeMode = "device";
  function readThemeMode() {
    const saved = localStorage.getItem(MAT_DARK_KEY);
    if (saved === "dark" || saved === "1") return "dark";
    if (saved === "light" || saved === "0") return "light";
    return "device";
  }
  function resolveDarkForMode(mode) {
    if (mode === "dark") return true;
    if (mode === "light") return false;
    return !!(prefersDarkQuery && prefersDarkQuery.matches);
  }
  function applyThemeMode(mode, skipRelayout) {
    currentThemeMode = THEME_MODES.includes(mode) ? mode : "device";
    const dark = resolveDarkForMode(currentThemeMode);
    document.documentElement.dataset.themeMode = currentThemeMode;
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    document.documentElement.classList.toggle("__mat_dark", dark);
    document.body.classList.toggle("__mat_dark", dark);
    if (matDarkBtn) {
      const meta = THEME_META[currentThemeMode];
      matDarkBtn.dataset.themeMode = currentThemeMode;
      matDarkBtn.removeAttribute("aria-pressed");
      matDarkBtn.setAttribute("aria-label", meta.label);
      matDarkBtn.setAttribute("data-dg-tooltip", meta.label);
      matDarkBtn.innerHTML = iconSvg(meta.icon, "__dg_icon-17");
      if (tooltipTarget === matDarkBtn && !tooltipEl.hidden) {
        tooltipEl.textContent = meta.label;
        positionTooltip();
      }
    }
    Object.values(materialFrames).forEach((f) => {
      try {
        f.contentWindow && f.contentWindow.postMessage({ type: "live-mat-dark", dark }, window.location.origin);
      } catch (e) {}
    });
    if (!skipRelayout && typeof renderPageBreaks === "function") renderPageBreaks();
  }
  applyThemeMode(readThemeMode(), true);
  if (prefersDarkQuery && prefersDarkQuery.addEventListener) {
    prefersDarkQuery.addEventListener("change", () => {
      if (currentThemeMode === "device") applyThemeMode("device");
    });
  }
  if (matDarkBtn) {
    matDarkBtn.addEventListener("click", () => {
      const next = THEME_MODES[(THEME_MODES.indexOf(currentThemeMode) + 1) % THEME_MODES.length];
      localStorage.setItem(MAT_DARK_KEY, next);
      applyThemeMode(next);
    });
  }
  window.addEventListener("storage", (ev) => {
    if (ev.key === MAT_DARK_KEY) applyThemeMode(readThemeMode());
  });

  // Zoom controls
  const requestedTab = params.get("tab");
  if (requestedTab) {
    switchTab(requestedTab);
    params.delete("tab");
    const cleanSearch = params.toString();
    history.replaceState(null, "", location.pathname + (cleanSearch ? `?${cleanSearch}` : "") + location.hash);
  } else {
    switchTab(sessionStorage.getItem(TAB_KEY) || "work");
  }

  function getActivePaperWidth() {
    try {
      if (typeof PAPER_SIZES !== "undefined" && typeof printPrefs !== "undefined" && PAPER_SIZES[printPrefs.paper]) {
        return PAPER_SIZES[printPrefs.paper].w;
      }
    } catch (e) {}
    return 816;
  }

  function computePagedZoom() {
    const leftEdge = document.body.classList.contains("__history_collapsed") || window.innerWidth <= 900 ? 0 : 230;
    const rightEdge = document.body.classList.contains("__comments_collapsed") ? 0 : 340;
    const paperW = getActivePaperWidth();
    const needed = paperW + 46;
    const avail = Math.max(240, window.innerWidth - leftEdge - rightEdge - 8);
    const fit = avail < needed ? Math.max(0.45, avail / needed) : 1;
    return fit * (currentZoom / 100);
  }

  function syncZoomOverflow(isPaged, pz) {
    if (!isPaged || document.body.classList.contains("__viewing_material")) {
      document.body.classList.remove("__zoom_overflow");
      return;
    }
    const leftEdge = document.body.classList.contains("__history_collapsed") || window.innerWidth <= 900 ? 0 : 230;
    const rightEdge = document.body.classList.contains("__comments_collapsed") ? 0 : 340;
    const paperW = getActivePaperWidth();
    const avail = Math.max(240, window.innerWidth - leftEdge - rightEdge - 8);
    document.body.classList.toggle("__zoom_overflow", pz * (paperW + 46) > avail + 1);
  }

  function applyZoom(pct) {
    currentZoom = Math.min(160, Math.max(60, pct));
    sessionStorage.setItem(ZOOM_KEY, String(currentZoom));
    const isPaged = document.body.classList.contains("__show_page_breaks");
    if (isPaged || currentZoom === 100) {
      docMainEl.style.zoom = "";
      docMainEl.style.removeProperty("--__doc_zoom");
    } else {
      const zStr = (currentZoom / 100).toFixed(2);
      docMainEl.style.zoom = zStr;
      docMainEl.style.setProperty("--__doc_zoom", zStr);
    }
    const pv = document.getElementById("__paged_view");
    const pz = computePagedZoom();
    if (pv) {
      pv.style.zoom = Math.abs(pz - 1) < 0.002 ? "" : pz.toFixed(3);
    }
    syncZoomOverflow(isPaged, pz);
    if (!isViewingNonPdfMaterial()) zoomLabelEl.textContent = currentZoom + "%";
  }

  zoomControlsEl.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-zoom]");
    if (!btn) return;
    const action = btn.dataset.zoom;
    if (isViewingNonPdfMaterial()) {
      if (action === "in") applyMatZoom(matZoom + 10);
      else if (action === "out") applyMatZoom(matZoom - 10);
      else if (action === "reset") applyMatZoom(100);
      return;
    }
    if (action === "in") applyZoom(currentZoom + 10);
    else if (action === "out") applyZoom(currentZoom - 10);
    else if (action === "reset") applyZoom(100);
    renderSectionWordLimits();
    renderPageBreaks();
  });

  applyZoom(currentZoom);
  renderComments();

  // Word counts & margin brackets
  const wcHudEl = document.getElementById("__wc_hud");
  function countWords(text) {
    const trimmed = String(text || "").trim();
    if (!trimmed) return 0;
    const matches = trimmed.match(/\S+/g);
    return matches ? matches.length : 0;
  }
  function extractLiveText(el, excludeSelector) {
    const clone = el.cloneNode(true);
    clone.querySelectorAll(".__page_gap, .__page_break_line, .__section_wc_bracket, .__section_wc_badge, del.__diff_del").forEach((node) => node.remove());
    if (excludeSelector && excludeSelector.trim()) {
      clone.querySelectorAll(excludeSelector).forEach((node) => node.remove());
    }
    clone.querySelectorAll("p, div, li, h1, h2, h3, h4, h5, h6, blockquote, tr, td, th, dt, dd, br, pre, section, article").forEach((node) => {
      node.after(document.createTextNode(" "));
    });
    return clone.textContent || "";
  }
  function getSectionLimitInfo(el) {
    const max = parseInt(el.dataset.wordMax || el.dataset.wordLimit || "0", 10);
    const min = parseInt(el.dataset.wordMin || "0", 10);
    const label = (el.dataset.limitLabel || "Section").trim();
    const excludeSel = el.dataset.limitExclude || "";
    const n = countWords(extractLiveText(el, excludeSel));
    let status = "ok";
    if (max > 0 && n > max) status = "over";
    else if (min > 0 && n < min) status = "under";
    return { n, min, max, label, status };
  }
  function renderSectionWordLimits() {
    const mainStyle = getComputedStyle(docMainEl);
    const outsideRight = (parseFloat(mainStyle.paddingRight) || 0) + (parseFloat(mainStyle.borderRightWidth) || 0) - 1;
    docMainEl.querySelectorAll("[data-word-max], [data-word-limit]").forEach((el) => {
      el.querySelectorAll(":scope > .__section_wc_bracket, :scope > .__section_wc_badge").forEach((b) => b.remove());
      const info = getSectionLimitInfo(el);
      if (!info.max) return;
      const excludeSel = (el.dataset.limitExclude || "").trim();
      const countedChildren = Array.from(el.children).filter((ch) => {
        if (ch.classList.contains("__section_wc_bracket") || ch.classList.contains("__section_wc_badge")) return false;
        if (excludeSel && ch.matches(excludeSel)) return false;
        return true;
      });
      let topPx = 0;
      let heightPx = el.offsetHeight;
      if (countedChildren.length) {
        const first = countedChildren[0];
        const last = countedChildren[countedChildren.length - 1];
        topPx = first.offsetTop;
        heightPx = (last.offsetTop + last.offsetHeight) - first.offsetTop;
      }
      const isOver = info.status === "over";
      const bracket = document.createElement("div");
      bracket.className = "__section_wc_bracket" + (isOver ? " over" : "");
      bracket.style.top = `${topPx}px`;
      bracket.style.height = `${Math.max(20, heightPx)}px`;
      bracket.style.left = `calc(100% + ${outsideRight}px)`;

      const badge = document.createElement("span");
      badge.className = "__section_wc_badge" + (isOver ? " over" : "");
      badge.innerHTML = `<span class="__wc_num">${info.n}</span><span class="__wc_den">${info.max}</span>`;
      const rangeText = info.min > 0 ? `${info.min} to ${info.max}` : `max ${info.max}`;
      badge.title = `${info.label}: ${info.n} words (limit: ${rangeText})`;

      bracket.appendChild(badge);
      el.appendChild(bracket);
    });
  }
  function countRangeWords(range) {
    const frag = range.cloneContents();
    const wrap = document.createElement("div");
    wrap.appendChild(frag);
    wrap.querySelectorAll(".__page_gap, .__page_break_line, .__section_wc_bracket, .__section_wc_badge, del.__diff_del").forEach((node) => node.remove());
    return countWords(wrap.innerText || wrap.textContent || "");
  }
  function updateSelectionWordCount() {
    const sel = window.getSelection();
    if (sel && sel.rangeCount > 0 && !sel.isCollapsed) {
      const range = sel.getRangeAt(0);
      const ancestor = range.commonAncestorContainer;
      const ancestorEl = ancestor.nodeType === 1 ? ancestor : ancestor.parentElement;
      if (ancestorEl && (docMainEl.contains(ancestorEl) || (pagedViewEl && pagedViewEl.contains(ancestorEl)))) {
        const selWords = countRangeWords(range);
        if (selWords > 0) {
          wcHudEl.classList.add("has-selection");
          const startEl = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
          const endEl = range.endContainer.nodeType === 1 ? range.endContainer : range.endContainer.parentElement;
          const secStart = startEl ? startEl.closest("[data-word-max], [data-word-limit]") : null;
          const secEnd = endEl ? endEl.closest("[data-word-max], [data-word-limit]") : null;
          const sec = (secStart && secStart === secEnd) ? secStart : ancestorEl.closest("[data-word-max], [data-word-limit]");
          if (sec) {
            const info = getSectionLimitInfo(sec);
            const cls = info.status === "over" ? "wc-over" : (info.status === "under" ? "wc-under" : "wc-ok");
            wcHudEl.innerHTML = `Selected: <strong>${selWords}</strong> ${selWords === 1 ? "word" : "words"} &middot; ${escapeHtml(info.label)}: <span class="${cls}">${info.n} / ${info.max}</span>`;
          } else {
            wcHudEl.innerHTML = `Selected: <strong>${selWords}</strong> ${selWords === 1 ? "word" : "words"}`;
          }
          return;
        }
      }
    }
    wcHudEl.classList.remove("has-selection");
    const totalWords = countWords(extractLiveText(docMainEl, ""));
    const firstLimited = showPageBreaks ? docMainEl.querySelector("[data-word-max], [data-word-limit]") : null;
    if (firstLimited) {
      const info = getSectionLimitInfo(firstLimited);
      if (info.max > 0) {
        const cls = info.status === "over" ? "wc-over" : (info.status === "under" ? "wc-under" : "wc-ok");
        wcHudEl.innerHTML = `${escapeHtml(info.label)}: <span class="${cls}">${info.n} / ${info.max}</span> &middot; Doc: <strong>${totalWords}</strong>`;
        return;
      }
    }
    wcHudEl.innerHTML = `Document: <strong>${totalWords}</strong> words`;
  }

  // Page preview & settings
  const PAGE_BREAKS_KEY = "live_page_breaks";
  const PRINT_PREFS_KEY = "live_print_prefs";
  const FONT_STACKS = {
    times: '"Times New Roman", Times, serif',
    georgia: 'Georgia, "Times New Roman", serif',
    garamond: '"EB Garamond", Garamond, Georgia, serif',
    arial: 'Arial, Helvetica, sans-serif',
    helvetica: '"Helvetica Neue", Helvetica, Arial, sans-serif',
    system: '"IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
  };
  const PAPER_OPTIONS = [
    { value: "letter", label: "US Letter (8.5 x 11 in)" },
    { value: "a4", label: "A4 (210 x 297 mm)" },
  ];
  const FONT_OPTIONS = [
    { value: "default", label: "Document default" },
    { value: "times", label: "Times New Roman" },
    { value: "georgia", label: "Georgia" },
    { value: "garamond", label: "EB Garamond / Garamond" },
    { value: "arial", label: "Arial" },
    { value: "helvetica", label: "Helvetica" },
    { value: "system", label: "IBM Plex Sans" },
  ];
  const PAPER_SIZES = {
    letter: { w: 816, h: 1056 },
    a4: { w: 794, h: 1123 },
  };
  const DEFAULT_PRINT_PREFS = { paper: "letter", font: "default", size: null, line: null, margin: 1.0 };

  function loadPrintPrefs() {
    try {
      const raw = JSON.parse(localStorage.getItem(PRINT_PREFS_KEY) || "null");
      if (!raw || typeof raw !== "object") return { ...DEFAULT_PRINT_PREFS };
      return {
        paper: PAPER_SIZES[raw.paper] ? raw.paper : "letter",
        font: raw.font === "default" || FONT_STACKS[raw.font] ? raw.font : "default",
        size: typeof raw.size === "number" && Number.isFinite(raw.size) ? Math.min(15, Math.max(8.5, raw.size)) : null,
        line: typeof raw.line === "number" && Number.isFinite(raw.line) ? Math.min(2.2, Math.max(1.0, raw.line)) : null,
        margin: typeof raw.margin === "number" && Number.isFinite(raw.margin) ? Math.min(1.5, Math.max(0.4, raw.margin)) : 1.0,
      };
    } catch {
      return { ...DEFAULT_PRINT_PREFS };
    }
  }
  let printPrefs = loadPrintPrefs();
  function savePrintPrefs() {
    try { localStorage.setItem(PRINT_PREFS_KEY, JSON.stringify(printPrefs)); } catch {}
  }

  let printStyleEl = document.getElementById("__live_print_style");
  if (!printStyleEl) {
    printStyleEl = document.createElement("style");
    printStyleEl.id = "__live_print_style";
    document.head.appendChild(printStyleEl);
  }

  const pageBreaksBtn = document.getElementById("__page_breaks_btn");
  const pageSettingsBtn = document.getElementById("__page_settings_btn");
  const pageSettingsPanel = document.getElementById("__page_settings_panel");
  const psPaper = document.getElementById("__ps_paper");
  const psFont = document.getElementById("__ps_font");
  const psSize = document.getElementById("__ps_size");
  const psSizeVal = document.getElementById("__ps_size_val");
  const psLine = document.getElementById("__ps_line");
  const psLineVal = document.getElementById("__ps_line_val");
  const psMargin = document.getElementById("__ps_margin");
  const psMarginVal = document.getElementById("__ps_margin_val");
  const psResetBtn = document.getElementById("__ps_reset_btn");
  const comboLiveEl = document.getElementById("__dg_combo_live");

  // List-only editable combobox controller (design-guide Controls §2)
  function initCombobox(rootEl, options, hiddenInput, onCommit) {
    const input = rootEl.querySelector(".__dg_combo_input");
    const menu = rootEl.querySelector(".__dg_combo_menu");
    let committed = hiddenInput.value || options[0].value;
    let activeIdx = -1;
    let filtered = options.slice();
    let isFiltering = false;

    function labelFor(val) {
      const hit = options.find((o) => o.value === val);
      return hit ? hit.label : options[0].label;
    }
    function renderOptions() {
      const q = isFiltering ? input.value.trim().toLocaleLowerCase() : "";
      filtered = q ? options.filter((o) => o.label.toLocaleLowerCase().includes(q)) : options.slice();
      if (!filtered.length) {
        menu.innerHTML = `<li class="__dg_combo_empty" role="presentation">No matching options</li>`;
        activeIdx = -1;
        input.removeAttribute("aria-activedescendant");
      } else {
        menu.innerHTML = filtered.map((o, i) => {
          const optId = `${menu.id}-opt-${i}`;
          const isSel = o.value === committed;
          return `<li id="${optId}" class="__dg_combo_option${isSel ? " selected" : ""}${i === activeIdx ? " active" : ""}" role="option" aria-selected="${isSel ? "true" : "false"}" data-value="${escapeHtml(o.value)}">${escapeHtml(o.label)}</li>`;
        }).join("");
        if (activeIdx >= filtered.length) activeIdx = 0;
        if (activeIdx >= 0) input.setAttribute("aria-activedescendant", `${menu.id}-opt-${activeIdx}`);
        else input.removeAttribute("aria-activedescendant");
      }
      if (comboLiveEl) {
        comboLiveEl.textContent = filtered.length === 1 ? "1 option available" : `${filtered.length} options available`;
      }
    }
    function openMenu(filterNow) {
      isFiltering = !!filterNow;
      renderOptions();
      menu.classList.add("open");
      input.setAttribute("aria-expanded", "true");
    }
    function closeMenu(restore) {
      isFiltering = false;
      menu.classList.remove("open");
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
      if (restore) input.value = labelFor(committed);
    }
    function commitValue(val) {
      const prev = committed;
      committed = val;
      hiddenInput.value = val;
      input.value = labelFor(val);
      closeMenu(false);
      if (prev !== val && onCommit) onCommit(val);
    }

    input.value = labelFor(committed);
    input.addEventListener("focus", () => {
      input.select();
      openMenu(false);
    });
    input.addEventListener("click", () => {
      if (!menu.classList.contains("open")) openMenu(false);
    });
    input.addEventListener("input", () => {
      activeIdx = 0;
      openMenu(true);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (!menu.classList.contains("open")) openMenu(false);
        if (filtered.length) {
          activeIdx = (activeIdx + 1) % filtered.length;
          renderOptions();
          const el = menu.children[activeIdx];
          if (el) el.scrollIntoView({ block: "nearest" });
        }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (!menu.classList.contains("open")) openMenu(false);
        if (filtered.length) {
          activeIdx = (activeIdx - 1 + filtered.length) % filtered.length;
          renderOptions();
          const el = menu.children[activeIdx];
          if (el) el.scrollIntoView({ block: "nearest" });
        }
      } else if (e.key === "Enter") {
        if (menu.classList.contains("open") && filtered.length) {
          e.preventDefault();
          const pick = filtered[Math.max(0, activeIdx)];
          if (pick) commitValue(pick.value);
        }
      } else if (e.key === "Escape") {
        if (menu.classList.contains("open")) {
          e.preventDefault();
          e.stopPropagation();
          closeMenu(true);
        }
      } else if (e.key === "Tab") {
        closeMenu(true);
      }
    });
    menu.addEventListener("mousedown", (e) => e.preventDefault());
    menu.addEventListener("click", (e) => {
      const opt = e.target.closest(".__dg_combo_option");
      if (opt) commitValue(opt.dataset.value);
    });
    document.addEventListener("click", (e) => {
      if (!rootEl.contains(e.target) && menu.classList.contains("open")) closeMenu(true);
    });

    return {
      setValue(val) {
        committed = val;
        hiddenInput.value = val;
        input.value = labelFor(val);
      },
      close() {
        closeMenu(true);
      },
    };
  }

  function updateRangeProgress(slider) {
    if (!slider) return;
    const min = parseFloat(slider.min);
    const max = parseFloat(slider.max);
    const val = parseFloat(slider.value);
    const pct = max > min ? ((val - min) / (max - min)) * 100 : 0;
    slider.style.setProperty("--range-progress", `${Math.max(0, Math.min(100, pct))}%`);
  }

  let showPageBreaks = sessionStorage.getItem(PAGE_BREAKS_KEY) === "on";
  const paperCombo = pageSettingsPanel
    ? initCombobox(pageSettingsPanel.querySelector('[data-dg-combo="paper"]'), PAPER_OPTIONS, psPaper, (val) => {
        printPrefs.paper = val;
        onPrefChange();
      })
    : null;
  const fontCombo = pageSettingsPanel
    ? initCombobox(pageSettingsPanel.querySelector('[data-dg-combo="font"]'), FONT_OPTIONS, psFont, (val) => {
        printPrefs.font = val;
        onPrefChange();
      })
    : null;

  function syncPrintPanelUI() {
    if (!psPaper) return;
    if (paperCombo) paperCombo.setValue(printPrefs.paper);
    if (fontCombo) fontCombo.setValue(printPrefs.font);
    psSize.value = String(printPrefs.size !== null ? printPrefs.size : 12);
    psSizeVal.textContent = printPrefs.size !== null ? `${printPrefs.size} pt` : "Default";
    psSize.setAttribute("aria-valuetext", psSizeVal.textContent);
    psLine.value = String(printPrefs.line !== null ? printPrefs.line : 1.6);
    psLineVal.textContent = printPrefs.line !== null ? printPrefs.line.toFixed(2) : "Default";
    psLine.setAttribute("aria-valuetext", psLineVal.textContent);
    psMargin.value = String(printPrefs.margin);
    psMarginVal.textContent = `${printPrefs.margin.toFixed(2)} in`;
    psMargin.setAttribute("aria-valuetext", psMarginVal.textContent);
    updateRangeProgress(psSize);
    updateRangeProgress(psLine);
    updateRangeProgress(psMargin);
  }

  function applyPrintStyles() {
    if (!showPageBreaks) {
      printStyleEl.textContent = "";
      docMainEl.style.removeProperty("--__paper_w");
      return;
    }
    const paper = PAPER_SIZES[printPrefs.paper] || PAPER_SIZES.letter;
    docMainEl.style.setProperty("--__paper_w", `${paper.w}px`);
    const fontRule = printPrefs.font !== "default" && FONT_STACKS[printPrefs.font]
      ? `font-family: ${FONT_STACKS[printPrefs.font]} !important;`
      : "";
    const sizeRule = printPrefs.size !== null ? `font-size: ${printPrefs.size}pt !important;` : "";
    const lineRule = printPrefs.line !== null ? `line-height: ${printPrefs.line} !important;` : "";
    const marginIn = `${printPrefs.margin}in`;
    const bodyOverrides = [fontRule, sizeRule, lineRule].filter(Boolean).join("\n  ");
    printStyleEl.textContent = `
@page { size: ${printPrefs.paper}; margin: ${marginIn}; }
body.__show_page_breaks > main.document {
  padding: ${marginIn} !important;
  ${bodyOverrides}
}
body.__show_page_breaks main.document.__page_clone {
  padding: 0 !important;
  width: 100% !important;
  min-width: 0 !important;
  max-width: none !important;
  ${bodyOverrides}
}
@media print {
  p, li { orphans: 2; widows: 2; }
  body, main.document { ${bodyOverrides} }
  main.document { padding: 0 !important; width: auto !important; min-width: 0 !important; max-width: none !important; }
}
`;
  }

  function setSettingsOpen(open) {
    if (!pageSettingsPanel || !pageSettingsBtn) return;
    const active = !!open && showPageBreaks;
    pageSettingsPanel.classList.toggle("open", active);
    pageSettingsBtn.classList.toggle("open", active);
    pageSettingsBtn.setAttribute("aria-expanded", active ? "true" : "false");
    if (!active) {
      if (paperCombo) paperCombo.close();
      if (fontCombo) fontCombo.close();
    }
  }

  let pagedViewEl = document.getElementById("__paged_view");
  if (!pagedViewEl) {
    pagedViewEl = document.createElement("div");
    pagedViewEl.id = "__paged_view";
    docMainEl.parentNode.insertBefore(pagedViewEl, docMainEl.nextSibling);
  }

  function renderPageBreaks() {
    docMainEl.querySelectorAll(".__page_gap, .__page_break_line").forEach((g) => g.remove());
    pagedViewEl.innerHTML = "";
    document.body.classList.toggle("__show_page_breaks", showPageBreaks);
    pageBreaksBtn.classList.toggle("active", showPageBreaks);
    pageBreaksBtn.setAttribute("aria-pressed", showPageBreaks ? "true" : "false");
    pageBreaksBtn.textContent = showPageBreaks ? "Pages: On" : "Pages: Off";
    applyPrintStyles();
    if (!showPageBreaks) {
      document.body.classList.remove("__paged_active");
      document.body.classList.remove("__zoom_overflow");
      if (currentZoom === 100) {
        docMainEl.style.zoom = "";
        docMainEl.style.removeProperty("--__doc_zoom");
      } else {
        const zStr = (currentZoom / 100).toFixed(2);
        docMainEl.style.zoom = zStr;
        docMainEl.style.setProperty("--__doc_zoom", zStr);
      }
      setSettingsOpen(false);
      void docMainEl.offsetHeight;
      renderSectionWordLimits();
      requestAnimationFrame(() => { if (!showPageBreaks) renderSectionWordLimits(); });
      updateSelectionWordCount();
      window.__liveDocRelayoutSeq = (window.__liveDocRelayoutSeq || 0) + 1;
      return;
    }

    document.body.classList.add("__paged_active");
    docMainEl.style.zoom = "";
    const mainStyle = getComputedStyle(docMainEl);
    const padTop = parseFloat(mainStyle.paddingTop) || printPrefs.margin * 96;
    const padBottom = parseFloat(mainStyle.paddingBottom) || printPrefs.margin * 96;
    const padLeft = parseFloat(mainStyle.paddingLeft) || printPrefs.margin * 96;
    const padRight = parseFloat(mainStyle.paddingRight) || printPrefs.margin * 96;
    const paper = PAPER_SIZES[printPrefs.paper] || PAPER_SIZES.letter;
    const sheetHeight = paper.h;
    const PAGE_CONTENT_H = Math.max(200, sheetHeight - padTop - padBottom);
    const contentTop = docMainEl.getBoundingClientRect().top + padTop;
    const contentBottom = docMainEl.getBoundingClientRect().bottom - padBottom;
    const totalContentH = Math.max(1, contentBottom - contentTop);

    function rectOf(el) {
      const r = el.getBoundingClientRect();
      return { top: r.top - contentTop, bottom: r.bottom - contentTop };
    }
    function getLineBoxes(el) {
      const rects = [];
      const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, {
        acceptNode(node) {
          if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
          const p = node.parentElement;
          if (!p) return NodeFilter.FILTER_REJECT;
          if (getComputedStyle(p).display === "none") return NodeFilter.FILTER_REJECT;
          return NodeFilter.FILTER_ACCEPT;
        },
      });
      let node;
      const range = document.createRange();
      while ((node = walker.nextNode())) {
        range.selectNodeContents(node);
        for (const r of Array.from(range.getClientRects())) {
          if (r.height < 1 || r.width < 1) continue;
          rects.push({ top: r.top - contentTop, bottom: r.bottom - contentTop });
        }
      }
      if (!rects.length) return [];
      rects.sort((a, b) => a.top - b.top);
      const lines = [];
      for (const r of rects) {
        const prev = lines[lines.length - 1];
        if (prev && r.top < prev.bottom - 2) {
          prev.top = Math.min(prev.top, r.top);
          prev.bottom = Math.max(prev.bottom, r.bottom);
        } else {
          lines.push({ top: r.top, bottom: r.bottom });
        }
      }
      return lines;
    }
    function isKeepWithNext(el) {
      if (/^H[1-6]$/.test(el.tagName)) return true;
      const st = getComputedStyle(el);
      return st.breakAfter === "avoid" || st.pageBreakAfter === "avoid";
    }

    const blocks = [];
    const SKIP_RECURSE_TAGS = new Set(["P", "LI", "DT", "DD", "H1", "H2", "H3", "H4", "H5", "H6", "PRE", "CODE", "IMG", "SVG", "CANVAS", "VIDEO", "AUDIO", "IFRAME", "HR", "BR", "TR", "TD", "TH"]);
    function hasDirectText(el) {
      for (const n of el.childNodes) {
        if (n.nodeType === Node.TEXT_NODE && n.nodeValue && n.nodeValue.trim()) return true;
      }
      return false;
    }
    function shouldRecurseInto(el, st) {
      if (SKIP_RECURSE_TAGS.has(el.tagName)) return false;
      const keepTogether = st.breakInside === "avoid" || st.pageBreakInside === "avoid";
      const elH = el.getBoundingClientRect().height;
      if (keepTogether && elH <= PAGE_CONTENT_H) return false;
      if (hasDirectText(el)) return false;
      const kids = Array.from(el.children).filter((c) => {
        if (
          c.classList.contains("__section_wc_bracket") ||
          c.classList.contains("__section_wc_badge") ||
          c.classList.contains("__page_gap") ||
          c.classList.contains("__page_break_line")
        ) return false;
        return getComputedStyle(c).display !== "none";
      });
      if (!kids.length) return false;
      if (el.tagName === "TABLE" || el.tagName === "THEAD" || el.tagName === "TBODY" || el.tagName === "TFOOT") {
        return true;
      }
      const isRowFlex = st.display.includes("flex") && !st.flexDirection.startsWith("column");
      const isGrid = st.display.includes("grid");
      if ((isRowFlex || isGrid) && elH <= PAGE_CONTENT_H) return false;
      return kids.some((c) => getComputedStyle(c).display !== "inline");
    }
    function collectBlocks(container) {
      for (const ch of Array.from(container.children)) {
        if (
          ch.classList.contains("__section_wc_bracket") ||
          ch.classList.contains("__section_wc_badge") ||
          ch.classList.contains("__page_gap") ||
          ch.classList.contains("__page_break_line")
        ) continue;
        if (ch.matches("hr.page-break")) { blocks.push(ch); continue; }
        const st = getComputedStyle(ch);
        if (st.display === "none") continue;
        if (shouldRecurseInto(ch, st)) collectBlocks(ch);
        else blocks.push(ch);
      }
    }
    collectBlocks(docMainEl);

    const slices = [];
    let sliceStartY = 0;
    let pageStartY = null;
    let lastBottomY = null;
    let pageBlocks = [];

    function pushSlice(start, end) {
      if (end > start + 0.5) slices.push({ startY: start, endY: end });
    }
    function sliceOversizedBlock(blk, r) {
      let originY = sliceStartY !== null ? sliceStartY : r.top;
      const lines = getLineBoxes(blk);
      if (lines.length >= 2) {
        let lineIdx = 0;
        let safety = 0;
        while (lineIdx < lines.length && safety++ < 2000) {
          let overflowIdx = -1;
          for (let i = lineIdx; i < lines.length; i++) {
            if (lines[i].bottom - originY > PAGE_CONTENT_H) { overflowIdx = i; break; }
          }
          if (overflowIdx === -1) break;
          let splitAt = overflowIdx;
          const remaining = lines.length - splitAt;
          if (splitAt - lineIdx >= 2 && remaining === 1 && splitAt - lineIdx > 2) splitAt -= 1;
          let breakY;
          if (splitAt <= lineIdx) {
            // Single line taller than remaining page height: cut cleanly before it if room was used, else step by PAGE_CONTENT_H
            if (lines[lineIdx].top > originY + 12) {
              breakY = lines[lineIdx].top - 1;
              pushSlice(originY, breakY);
              originY = breakY;
              continue;
            }
            breakY = originY + PAGE_CONTENT_H;
            pushSlice(originY, breakY);
            originY = breakY;
            while (lineIdx < lines.length && lines[lineIdx].bottom <= originY + 1) lineIdx++;
            continue;
          }
          breakY = (lines[splitAt - 1].bottom + lines[splitAt].top) / 2;
          if (breakY <= originY + 1 || breakY > originY + PAGE_CONTENT_H + 4) {
            breakY = Math.min(originY + PAGE_CONTENT_H, Math.max(originY + 1, lines[splitAt - 1].bottom));
          }
          pushSlice(originY, breakY);
          originY = breakY;
          lineIdx = splitAt;
        }
      }
      // Fallback pixel slicing if block still exceeds one page (e.g. tall image/box without line boxes)
      let pxSafety = 0;
      while (r.bottom - originY > PAGE_CONTENT_H + 0.5 && pxSafety++ < 500) {
        pushSlice(originY, originY + PAGE_CONTENT_H);
        originY += PAGE_CONTENT_H;
      }
      sliceStartY = originY;
      pageStartY = originY;
      lastBottomY = Math.max(originY, r.bottom);
      pageBlocks = [blk];
    }

    for (const blk of blocks) {
      if (blk.matches("hr.page-break")) {
        if (pageBlocks.length > 0 && sliceStartY !== null) {
          pushSlice(sliceStartY, Math.max(sliceStartY + 1, lastBottomY));
          pageStartY = null; lastBottomY = null; pageBlocks = []; sliceStartY = null;
        }
        continue;
      }
      const r = rectOf(blk);
      if (pageStartY === null) {
        pageStartY = r.top;
        if (sliceStartY === null) sliceStartY = r.top;
        if (r.bottom - sliceStartY > PAGE_CONTENT_H) {
          sliceOversizedBlock(blk, r);
        } else {
          lastBottomY = r.bottom;
          pageBlocks = [blk];
        }
        continue;
      }
      const originY = sliceStartY !== null ? sliceStartY : pageStartY;
      if (r.bottom - originY <= PAGE_CONTENT_H) {
        lastBottomY = Math.max(lastBottomY, r.bottom);
        pageBlocks.push(blk);
        continue;
      }
      const st = getComputedStyle(blk);
      const keepTogether = /^H[1-6]$/.test(blk.tagName) || st.breakInside === "avoid" || st.pageBreakInside === "avoid";
      const blkH = r.bottom - r.top;
      const splittableTag = blk.tagName === "P" || blk.tagName === "LI" || blk.tagName === "DT" || blk.tagName === "DD" || blk.tagName === "BLOCKQUOTE" || blk.tagName === "PRE";
      const lines = !keepTogether && splittableTag ? getLineBoxes(blk) : [];
      if (lines.length >= 4 || blkH > PAGE_CONTENT_H) {
        if (keepTogether && blkH <= PAGE_CONTENT_H) {
          // fall through to push intact to next page
        } else if (lines.length >= 4) {
          let lineIdx = 0;
          let didSplit = false;
          let curOrigin = originY;
          while (lineIdx < lines.length) {
            let overflowIdx = -1;
            for (let i = lineIdx; i < lines.length; i++) {
              if (lines[i].bottom - curOrigin > PAGE_CONTENT_H) { overflowIdx = i; break; }
            }
            if (overflowIdx === -1) break;
            let splitAt = overflowIdx;
            const remaining = lines.length - splitAt;
            if (splitAt - lineIdx >= 2 && remaining === 1 && splitAt - lineIdx > 2) splitAt -= 1;
            if (splitAt - lineIdx < 2) { if (!didSplit) break; splitAt = overflowIdx; }
            if (splitAt === 0 && !didSplit) break;
            let breakY = (lines[splitAt - 1].bottom + lines[splitAt].top) / 2;
            if (breakY <= curOrigin + 1 || breakY > curOrigin + PAGE_CONTENT_H + 4) {
              breakY = Math.min(curOrigin + PAGE_CONTENT_H, Math.max(curOrigin + 1, lines[splitAt - 1].bottom));
            }
            pushSlice(curOrigin, breakY);
            curOrigin = breakY;
            pageStartY = lines[splitAt].top;
            lineIdx = splitAt;
            didSplit = true;
          }
          if (didSplit) {
            sliceStartY = curOrigin;
            lastBottomY = Math.max(curOrigin, lines[lines.length - 1].bottom);
            pageBlocks = [blk];
            if (lastBottomY - sliceStartY > PAGE_CONTENT_H) {
              sliceOversizedBlock(blk, { top: sliceStartY, bottom: lastBottomY });
            }
            continue;
          }
        }
      }
      const pulled = [];
      while (pageBlocks.length > 1 && pulled.length < 3 && isKeepWithNext(pageBlocks[pageBlocks.length - 1])) {
        pulled.unshift(pageBlocks.pop());
      }
      const breakTarget = pulled.length ? pulled[0] : blk;
      const prevEndEl = pageBlocks[pageBlocks.length - 1];
      let breakY = (rectOf(prevEndEl).bottom + rectOf(breakTarget).top) / 2;
      if (breakY <= originY + 1) breakY = Math.max(originY + 1, rectOf(prevEndEl).bottom);
      if (breakY > originY + PAGE_CONTENT_H + 4) breakY = originY + PAGE_CONTENT_H;
      pushSlice(originY, breakY);
      sliceStartY = breakY;
      pageStartY = rectOf(breakTarget).top;
      if (r.bottom - sliceStartY > PAGE_CONTENT_H) {
        sliceOversizedBlock(blk, r);
      } else {
        lastBottomY = r.bottom;
        pageBlocks = [...pulled, blk];
      }
    }

    if (sliceStartY !== null && totalContentH > sliceStartY + 0.5) pushSlice(sliceStartY, totalContentH);
    const rawSlices = slices.length ? slices : [{ startY: 0, endY: totalContentH }];
    const finalSlices = [];
    for (const sl of rawSlices) {
      let s = sl.startY;
      const e = sl.endY;
      if (e <= s) continue;
      while (e - s > PAGE_CONTENT_H + 1) {
        finalSlices.push({ startY: s, endY: s + PAGE_CONTENT_H });
        s += PAGE_CONTENT_H;
      }
      if (e > s + 0.5) finalSlices.push({ startY: s, endY: e });
    }
    if (!finalSlices.length) finalSlices.push({ startY: 0, endY: totalContentH });
    slices.length = 0;
    finalSlices.forEach((s) => slices.push(s));

    const baseClone = docMainEl.cloneNode(true);
    baseClone.removeAttribute("id");
    baseClone.querySelectorAll(".__section_wc_bracket, .__section_wc_badge, .__page_gap, .__page_break_line, hr.page-break").forEach((n) => n.remove());

    const pz = computePagedZoom();
    pagedViewEl.style.zoom = Math.abs(pz - 1) < 0.002 ? "" : pz.toFixed(3);
    syncZoomOverflow(true, pz);
    const sheetEls = [];
    slices.forEach((sl, idx) => {
      const sheet = document.createElement("div");
      sheet.className = "__page_sheet";
      sheet.style.width = `${paper.w}px`;
      sheet.style.height = `${paper.h}px`;
      sheet.style.padding = `${padTop}px ${padRight}px ${padBottom}px ${padLeft}px`;
      const vp = document.createElement("div");
      vp.className = "__page_viewport";
      vp.style.height = `${Math.max(1, sl.endY - sl.startY)}px`;
      const clone = baseClone.cloneNode(true);
      clone.className = (clone.className ? clone.className + " " : "") + "__page_clone";
      clone.style.transform = `translateY(-${sl.startY}px)`;
      clone.style.padding = "0";
      clone.style.margin = "0";
      clone.style.width = "100%";
      clone.style.minWidth = "0";
      clone.style.maxWidth = "none";
      clone.style.zoom = "";
      const footer = document.createElement("div");
      footer.className = "__page_footer_num";
      footer.textContent = `Page ${idx + 1} / ${slices.length}`;
      vp.appendChild(clone);
      sheet.appendChild(vp);
      sheet.appendChild(footer);
      pagedViewEl.appendChild(sheet);
      sheetEls.push(sheet);
    });

    function mapYToPaged(y) {
      for (let i = 0; i < slices.length; i++) {
        const sl = slices[i];
        if (y <= sl.endY || i === slices.length - 1) {
          const clamped = Math.max(sl.startY, Math.min(sl.endY, y));
          return sheetEls[i].offsetTop + padTop + (clamped - sl.startY);
        }
      }
      return 0;
    }
    docMainEl.querySelectorAll("[data-word-max], [data-word-limit]").forEach((el) => {
      const info = getSectionLimitInfo(el);
      if (!info.max) return;
      const excludeSel = (el.dataset.limitExclude || "").trim();
      const countedChildren = Array.from(el.children).filter((ch) => {
        if (ch.classList.contains("__section_wc_bracket") || ch.classList.contains("__section_wc_badge")) return false;
        if (excludeSel && ch.matches(excludeSel)) return false;
        return true;
      });
      let yStart = rectOf(el).top;
      let yEnd = rectOf(el).bottom;
      if (countedChildren.length) {
        yStart = rectOf(countedChildren[0]).top;
        yEnd = rectOf(countedChildren[countedChildren.length - 1]).bottom;
      }
      const topPx = mapYToPaged(yStart);
      const botPx = mapYToPaged(yEnd);
      const isOver = info.status === "over";
      const bracket = document.createElement("div");
      bracket.className = "__section_wc_bracket" + (isOver ? " over" : "");
      bracket.style.top = `${topPx}px`;
      bracket.style.height = `${Math.max(20, botPx - topPx)}px`;
      bracket.style.left = "calc(100% - 1px)";
      const badge = document.createElement("span");
      badge.className = "__section_wc_badge" + (isOver ? " over" : "");
      badge.innerHTML = `<span class="__wc_num">${info.n}</span><span class="__wc_den">${info.max}</span>`;
      const rangeText = info.min > 0 ? `${info.min} to ${info.max}` : `max ${info.max}`;
      badge.title = `${info.label}: ${info.n} words (limit: ${rangeText})`;
      bracket.appendChild(badge);
      pagedViewEl.appendChild(bracket);
    });

    updateSelectionWordCount();
    window.__liveDocRelayoutSeq = (window.__liveDocRelayoutSeq || 0) + 1;
  }

  function onPrefChange() {
    savePrintPrefs();
    syncPrintPanelUI();
    renderPageBreaks();
  }

  pageBreaksBtn.addEventListener("click", () => {
    showPageBreaks = !showPageBreaks;
    sessionStorage.setItem(PAGE_BREAKS_KEY, showPageBreaks ? "on" : "off");
    if (!showPageBreaks) setSettingsOpen(false);
    renderPageBreaks();
  });

  syncPrintPanelUI();
  if (pageSettingsBtn && pageSettingsPanel) {
    pageSettingsBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      setSettingsOpen(!pageSettingsPanel.classList.contains("open"));
    });
    pageSettingsPanel.addEventListener("click", (e) => e.stopPropagation());
    document.addEventListener("click", () => setSettingsOpen(false));
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") setSettingsOpen(false);
    });
    psSize.addEventListener("input", () => { printPrefs.size = parseFloat(psSize.value); onPrefChange(); });
    psLine.addEventListener("input", () => { printPrefs.line = parseFloat(psLine.value); onPrefChange(); });
    psMargin.addEventListener("input", () => { printPrefs.margin = parseFloat(psMargin.value); onPrefChange(); });
    psResetBtn.addEventListener("click", () => {
      printPrefs = { ...DEFAULT_PRINT_PREFS };
      onPrefChange();
      showToast("Page layout reset", "neutral");
    });
  }

  // Exports (PDF, Git, Markdown)
  async function runDownloadExport(btn, urlPath, fallbackName, okMsg, onError) {
    const origHtml = btn ? btn.innerHTML : "";
    if (btn) {
      const w = btn.getBoundingClientRect().width;
      if (w > 0) btn.style.minWidth = Math.ceil(w) + "px";
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
      btn.innerHTML = iconSvg("loader-circle", "__dg_spinner");
    }
    try {
      const res = await fetch(urlPath, { cache: "no-store" });
      if (!res.ok) {
        if (onError) onError();
        else showToast("Export failed", "danger");
        return;
      }
      const blob = await res.blob();
      const cd = res.headers.get("Content-Disposition") || "";
      const m = cd.match(/filename="([^"]+)"/);
      const fname = m ? m[1] : fallbackName;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = fname;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      showToast(okMsg || `Exported ${fname}`, "good");
    } catch {
      if (onError) onError();
      else showToast("Export failed", "danger");
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.removeAttribute("aria-busy");
        btn.style.minWidth = "";
        btn.innerHTML = origHtml;
      }
    }
  }

  function exportPdf() {
    let pdfUrl = `${API_BASE}/__export.pdf`;
    if (showPageBreaks) {
      const qp = new URLSearchParams();
      qp.set("paper", printPrefs.paper);
      qp.set("margin", String(printPrefs.margin));
      if (printPrefs.font !== "default") qp.set("font", printPrefs.font);
      if (printPrefs.size !== null) qp.set("size", String(printPrefs.size));
      if (printPrefs.line !== null) qp.set("line", String(printPrefs.line));
      pdfUrl += "?" + qp.toString();
    }
    runDownloadExport(exportPdfBtn, pdfUrl, "document.pdf", "PDF exported", () => {
      showToast("PDF export unavailable, opening print dialog", "caution");
      window.print();
    });
  }

  function exportGit() {
    runDownloadExport(exportGitBtn, `${API_BASE}/__export.git.zip`, "document-git.zip", "Git history exported", () => {
      showToast("No Git repository for this project", "caution");
    });
  }

  function nodeToMarkdown(node) {
    if (node.nodeType === 3) return node.nodeValue.replace(/\s+/g, " ");
    if (node.nodeType !== 1) return "";
    const tag = node.tagName.toLowerCase();
    if (
      tag === "script" || tag === "style" || tag === "del" ||
      node.classList.contains("__section_wc_bracket") ||
      node.classList.contains("__section_wc_badge") ||
      node.classList.contains("__page_gap") ||
      node.classList.contains("callout")
    ) return "";
    const inner = () => Array.from(node.childNodes).map(nodeToMarkdown).join("");
    if (/^h[1-6]$/.test(tag)) return `\n\n${"#".repeat(Number(tag[1]))} ${inner().trim()}\n\n`;
    if (tag === "p") return `\n\n${inner().trim()}\n\n`;
    if (tag === "br") return "\n";
    if (tag === "hr") return "\n\n---\n\n";
    if (tag === "strong" || tag === "b") return `**${inner().trim()}**`;
    if (tag === "em" || tag === "i") return `*${inner().trim()}*`;
    if (tag === "code") return `\`${node.textContent}\``;
    if (tag === "pre") return `\n\n\`\`\`\n${node.textContent}\n\`\`\`\n\n`;
    if (tag === "blockquote") return `\n\n> ${inner().trim().replace(/\n+/g, "\n> ")}\n\n`;
    if (tag === "a") return `[${inner().trim()}](${node.getAttribute("href") || ""})`;
    if (tag === "li") return `- ${inner().trim()}\n`;
    if (tag === "ul" || tag === "ol") return `\n\n${inner()}\n`;
    return inner();
  }

  function exportMarkdown() {
    const md = nodeToMarkdown(docMainEl).replace(/\n{3,}/g, "\n\n").trim() + "\n";
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    const titleSlug = (document.title || "document").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "document";
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${titleSlug}.md`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast("Exported as Markdown", "good");
  }

  const exportPdfBtn = document.getElementById("__export_pdf_btn");
  const exportGitBtn = document.getElementById("__export_git_btn");
  if (exportPdfBtn) exportPdfBtn.addEventListener("click", exportPdf);
  if (exportGitBtn) exportGitBtn.addEventListener("click", exportGit);

  // Sidebar collapse / expand
  const HIST_COLLAPSED_KEY = "live_history_collapsed";
  const COMM_COLLAPSED_KEY = "live_comments_collapsed";
  const toggleHistBtn = document.getElementById("__toggle_history_btn");
  const reopenHistBtn = document.getElementById("__reopen_history_btn");
  const toggleCommBtn = document.getElementById("__toggle_comments_btn");
  const reopenCommBtn = document.getElementById("__reopen_comments_btn");

  let paneRelayoutTimer = null;
  window.__liveDocPaneRelayoutPending = false;
  function schedulePaneRelayout() {
    if (paneRelayoutTimer) clearTimeout(paneRelayoutTimer);
    window.__liveDocPaneRelayoutPending = true;
    paneRelayoutTimer = setTimeout(() => {
      paneRelayoutTimer = null;
      renderSectionWordLimits();
      renderPageBreaks();
      window.__liveDocPaneRelayoutPending = false;
    }, 180);
  }
  function setHistoryCollapsed(collapsed, skipRender) {
    document.body.classList.toggle("__history_collapsed", !!collapsed);
    sessionStorage.setItem(HIST_COLLAPSED_KEY, collapsed ? "1" : "0");
    if (!skipRender) schedulePaneRelayout();
  }
  function setCommentsCollapsed(collapsed, skipRender) {
    document.body.classList.toggle("__comments_collapsed", !!collapsed);
    sessionStorage.setItem(COMM_COLLAPSED_KEY, collapsed ? "1" : "0");
    if (!skipRender) schedulePaneRelayout();
  }
  toggleHistBtn.addEventListener("click", () => setHistoryCollapsed(true));
  reopenHistBtn.addEventListener("click", () => setHistoryCollapsed(false));
  toggleCommBtn.addEventListener("click", () => setCommentsCollapsed(true));
  reopenCommBtn.addEventListener("click", () => setCommentsCollapsed(false));

  setHistoryCollapsed(sessionStorage.getItem(HIST_COLLAPSED_KEY) === "1", true);
  const initialCommCollapsed = sessionStorage.getItem(COMM_COLLAPSED_KEY);
  setCommentsCollapsed(initialCommCollapsed === null ? window.innerWidth <= 900 : initialCommCollapsed === "1", true);

  // Spotlight Command Palette & Keyboard Shortcuts Dialog (design-guide Foundations)
  const spotlightTrigger = document.getElementById("__spotlight_trigger");
  const spotlightDialog = document.getElementById("__spotlight_dialog");
  const spotlightInput = document.getElementById("__spotlight_input");
  const spotlightResults = document.getElementById("__spotlight_results");
  const shortcutsDialog = document.getElementById("__shortcuts_dialog");
  const shortcutsListEl = document.getElementById("__shortcuts_list");

  let spotlightMode = "commands";
  let spotlightItems = [];
  let spotlightActiveIdx = 0;

  function formatKeysHtml(keys) {
    return `<span class="__dg_shortcut_keys" aria-hidden="true">${keys.map((k) => `<kbd class="__dg_kbd">${escapeHtml(k)}</kbd>`).join("")}</span>`;
  }

  function getCommands() {
    return [
      { id: "jump", label: "Jump to...", keys: [ALT_LABEL, "J"], aria: "Alt+J", run: () => switchSpotlightMode("destinations") },
      { id: "md", label: "Export as Markdown", keys: [ALT_LABEL, "Shift", "M"], aria: "Alt+Shift+M", run: () => { closeModal(spotlightDialog); exportMarkdown(); } },
      { id: "pdf", label: "Export as PDF", keys: [ALT_LABEL, "Shift", "P"], aria: "Alt+Shift+P", run: () => { closeModal(spotlightDialog); exportPdf(); } },
      { id: "git", label: "Export Git history", keys: [ALT_LABEL, "Shift", "G"], aria: "Alt+Shift+G", run: () => { closeModal(spotlightDialog); exportGit(); } },
      { id: "pages", label: "Toggle page preview", keys: [ALT_LABEL, "Shift", "B"], aria: "Alt+Shift+B", run: () => { closeModal(spotlightDialog); pageBreaksBtn.click(); } },
      { id: "hist", label: "Toggle edit history", keys: [ALT_LABEL, "Shift", "H"], aria: "Alt+Shift+H", run: () => { closeModal(spotlightDialog); setHistoryCollapsed(!document.body.classList.contains("__history_collapsed")); } },
      { id: "comm", label: "Toggle comments", keys: [ALT_LABEL, "Shift", "C"], aria: "Alt+Shift+C", run: () => { closeModal(spotlightDialog); setCommentsCollapsed(!document.body.classList.contains("__comments_collapsed")); } },
      { id: "theme", label: "Cycle theme (Light / Dark / Device)", keys: [ALT_LABEL, "Shift", "T"], aria: "Alt+Shift+T", run: () => { closeModal(spotlightDialog); matDarkBtn.click(); } },
      { id: "shortcuts", label: "Keyboard shortcuts", keys: [ALT_LABEL, "/"], aria: "Alt+/", run: () => { closeModal(spotlightDialog); openShortcutsDialog(spotlightTrigger); } },
    ];
  }

  function getDestinations() {
    const dests = [];
    const seen = new Set();
    docMainEl.querySelectorAll("h1, h2, h3, section[id]").forEach((el) => {
      if (el.closest(".callout")) return;
      const heading = el.matches("h1, h2, h3") ? el : el.querySelector("h1, h2, h3");
      const text = (heading ? heading.textContent : el.id).replace(/\s+/g, " ").trim();
      if (!text || seen.has(text)) return;
      seen.add(text);
      const n = dests.length + 1;
      const keyDigit = n <= 9 ? String(n) : (n === 10 ? "0" : null);
      dests.push({
        id: `dest-sec-${n}`,
        label: `${String(n).padStart(2, "0")} ${text}`,
        keys: keyDigit ? [ALT_LABEL, keyDigit] : [],
        aria: keyDigit ? `Alt+${keyDigit}` : "",
        run: () => {
          closeModal(spotlightDialog);
          switchTab("work");
          requestAnimationFrame(() => el.scrollIntoView({ behavior: "smooth", block: "start" }));
        },
      });
    });
    MATERIALS.forEach((m) => {
      const n = dests.length + 1;
      const keyDigit = n <= 9 ? String(n) : (n === 10 ? "0" : null);
      dests.push({
        id: `dest-mat-${m.id}`,
        label: `${String(n).padStart(2, "0")} Tab: ${m.title}`,
        keys: keyDigit ? [ALT_LABEL, keyDigit] : [],
        aria: keyDigit ? `Alt+${keyDigit}` : "",
        run: () => {
          closeModal(spotlightDialog);
          switchTab(m.id);
        },
      });
    });
    PROJECTS.forEach((p) => {
      if (p.id === PROJECT_ID) return;
      const n = dests.length + 1;
      const keyDigit = n <= 9 ? String(n) : (n === 10 ? "0" : null);
      dests.push({
        id: `dest-proj-${p.id}`,
        label: `${String(n).padStart(2, "0")} Project: ${p.title}`,
        keys: keyDigit ? [ALT_LABEL, keyDigit] : [],
        aria: keyDigit ? `Alt+${keyDigit}` : "",
        run: () => {
          closeModal(spotlightDialog);
          if (p.url) window.location.href = p.url;
        },
      });
    });
    return dests;
  }

  function renderSpotlightResults() {
    const pool = spotlightMode === "destinations" ? getDestinations() : getCommands();
    const q = spotlightInput.value.trim().toLowerCase();
    spotlightItems = q ? pool.filter((it) => it.label.toLowerCase().includes(q)) : pool;
    if (spotlightActiveIdx >= spotlightItems.length) spotlightActiveIdx = 0;
    if (!spotlightItems.length) {
      spotlightResults.innerHTML = `<li class="__dg_spotlight_empty" role="presentation">${spotlightMode === "destinations" ? "No matching destinations" : "No matching commands"}</li>`;
      spotlightInput.removeAttribute("aria-activedescendant");
      return;
    }
    spotlightResults.innerHTML = spotlightItems.map((it, i) => {
      const oid = `__sp_opt_${i}`;
      const act = i === spotlightActiveIdx;
      const keysHtml = it.keys && it.keys.length ? formatKeysHtml(it.keys) : "";
      return `<li id="${oid}" class="__dg_spotlight_option${act ? " active" : ""}" role="option" aria-selected="${act ? "true" : "false"}"${it.aria ? ` aria-keyshortcuts="${it.aria}"` : ""} data-idx="${i}">
        <span class="__dg_spotlight_label">${escapeHtml(it.label)}</span>
        ${keysHtml}
      </li>`;
    }).join("");
    spotlightInput.setAttribute("aria-activedescendant", `__sp_opt_${spotlightActiveIdx}`);
  }

  function switchSpotlightMode(mode) {
    spotlightMode = mode;
    spotlightInput.value = "";
    spotlightActiveIdx = 0;
    const isDest = mode === "destinations";
    spotlightDialog.setAttribute("aria-label", isDest ? "Jump to a destination" : "Search and commands");
    spotlightInput.setAttribute("aria-label", isDest ? "Jump to a destination" : "Search and commands");
    spotlightInput.placeholder = isDest ? "Jump to a destination..." : "Search commands...";
    spotlightResults.setAttribute("aria-label", isDest ? "Destinations" : "Commands");
    renderSpotlightResults();
    spotlightInput.focus();
  }

  function openSpotlight(mode = "commands") {
    if (!spotlightDialog) return;
    if (spotlightDialog.open) {
      switchSpotlightMode(mode);
      return;
    }
    openModal(spotlightDialog, spotlightTrigger, spotlightInput);
    switchSpotlightMode(mode);
  }

  function openShortcutsDialog(invoker) {
    if (!shortcutsListEl) return;
    const rows = [
      { label: "Open search and commands", keys: [["Ctrl", "K"], [isApple ? "\u2318" : "Meta", "K"], ["Ctrl", "Space"]] },
      ...getCommands().map((c) => ({ label: c.label, keys: [c.keys] })),
    ];
    shortcutsListEl.innerHTML = rows.map((row) => {
      const kHtml = row.keys.map((combo) => formatKeysHtml(combo)).join(`<span style="color:var(--__dg-faint);font-size:12px;padding:0 2px;">or</span>`);
      return `<div class="__dg_shortcut_row"><dt>${escapeHtml(row.label)}</dt><dd>${kHtml}</dd></div>`;
    }).join("");
    openModal(shortcutsDialog, invoker || spotlightTrigger);
  }

  if (spotlightTrigger) spotlightTrigger.addEventListener("click", () => openSpotlight("commands"));
  if (spotlightInput) {
    spotlightInput.addEventListener("input", () => { spotlightActiveIdx = 0; renderSpotlightResults(); });
    spotlightInput.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (spotlightItems.length) { spotlightActiveIdx = (spotlightActiveIdx + 1) % spotlightItems.length; renderSpotlightResults(); spotlightResults.children[spotlightActiveIdx]?.scrollIntoView({ block: "nearest" }); }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (spotlightItems.length) { spotlightActiveIdx = (spotlightActiveIdx - 1 + spotlightItems.length) % spotlightItems.length; renderSpotlightResults(); spotlightResults.children[spotlightActiveIdx]?.scrollIntoView({ block: "nearest" }); }
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (spotlightItems[spotlightActiveIdx]) spotlightItems[spotlightActiveIdx].run();
      }
    });
  }
  if (spotlightResults) {
    spotlightResults.addEventListener("click", (e) => {
      const opt = e.target.closest(".__dg_spotlight_option");
      if (!opt) return;
      const item = spotlightItems[Number(opt.dataset.idx)];
      if (item) item.run();
    });
  }

  // Global keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    const t = e.target;
    const inSpotlight = spotlightDialog && spotlightDialog.open && t === spotlightInput;
    const inOtherModal = !inSpotlight && document.querySelector("dialog[open]");
    const inEditable = !inSpotlight && t && (
      t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable
    );
    if (inOtherModal || inEditable) return;

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openSpotlight("commands");
      return;
    }
    if (e.ctrlKey && e.code === "Space") {
      e.preventDefault();
      openSpotlight("commands");
      return;
    }
    if (!e.altKey || e.ctrlKey || e.metaKey) return;

    const k = e.key.toLowerCase();
    if (e.shiftKey) {
      if (k === "m") { e.preventDefault(); if (spotlightDialog.open) closeModal(spotlightDialog); exportMarkdown(); }
      else if (k === "p") { e.preventDefault(); if (spotlightDialog.open) closeModal(spotlightDialog); exportPdf(); }
      else if (k === "g") { e.preventDefault(); if (spotlightDialog.open) closeModal(spotlightDialog); exportGit(); }
      else if (k === "b") { e.preventDefault(); if (spotlightDialog.open) closeModal(spotlightDialog); pageBreaksBtn.click(); }
      else if (k === "h") { e.preventDefault(); if (spotlightDialog.open) closeModal(spotlightDialog); setHistoryCollapsed(!document.body.classList.contains("__history_collapsed")); }
      else if (k === "c") { e.preventDefault(); if (spotlightDialog.open) closeModal(spotlightDialog); setCommentsCollapsed(!document.body.classList.contains("__comments_collapsed")); }
      else if (k === "t") { e.preventDefault(); if (spotlightDialog.open) closeModal(spotlightDialog); matDarkBtn.click(); }
    } else {
      if (k === "j") { e.preventDefault(); openSpotlight("destinations"); }
      else if (e.key === "/") { e.preventDefault(); if (spotlightDialog.open) closeModal(spotlightDialog); openShortcutsDialog(spotlightTrigger); }
      else if (/^[0-9]$/.test(e.key)) {
        const idx = e.key === "0" ? 9 : Number(e.key) - 1;
        const dests = getDestinations();
        if (dests[idx]) { e.preventDefault(); dests[idx].run(); }
      }
    }
  });

  document.addEventListener("selectionchange", updateSelectionWordCount);
  document.addEventListener("mouseup", updateSelectionWordCount);
  window.addEventListener("resize", () => {
    renderSectionWordLimits();
    renderPageBreaks();
  });

  renderSectionWordLimits();
  renderPageBreaks();
  updateSelectionWordCount();

  // Diff hunk navigation
  const diffNavEl = document.getElementById("__diff_nav");
  const diffNavLabelEl = document.getElementById("__diff_nav_label");
  const diffPrevBtn = document.getElementById("__diff_prev");
  const diffNextBtn = document.getElementById("__diff_next");
  const diffHunks = [];
  Array.from(docMainEl.querySelectorAll("ins.__diff_add, del.__diff_del")).forEach((el) => {
    const prev = diffHunks[diffHunks.length - 1];
    if (prev && prev.parentElement === el.parentElement && Math.abs(el.getBoundingClientRect().top - prev.getBoundingClientRect().top) < 28) return;
    el.dataset.diffIdx = String(diffHunks.length);
    diffHunks.push(el);
  });
  if (showPageBreaks && diffHunks.length) renderPageBreaks();
  let activeDiffIdx = 0;

  function jumpToDiff(idx, smooth) {
    if (!diffHunks.length) return;
    activeDiffIdx = ((idx % diffHunks.length) + diffHunks.length) % diffHunks.length;
    document.querySelectorAll(".__diff_focus").forEach((n) => n.classList.remove("__diff_focus"));
    let target = diffHunks[activeDiffIdx];
    const isPaged = document.body.classList.contains("__paged_active");
    const pv = document.getElementById("__paged_view");
    if (isPaged && pv) {
      const clones = Array.from(pv.querySelectorAll(`[data-diff-idx="${activeDiffIdx}"]`));
      let visTarget = null;
      for (const c of clones) {
        const vp = c.closest(".__page_viewport");
        if (!vp) continue;
        const cr = c.getBoundingClientRect();
        const vr = vp.getBoundingClientRect();
        if (cr.bottom > vr.top + 1 && cr.top < vr.bottom - 1) {
          visTarget = c;
          break;
        }
      }
      if (!visTarget && clones.length) visTarget = clones[0];
      if (visTarget) target = visTarget;
    }
    target.classList.add("__diff_focus");
    if (diffNavLabelEl) diffNavLabelEl.textContent = `${activeDiffIdx + 1} / ${diffHunks.length}`;
    const rect = target.getBoundingClientRect();
    const topY = Math.max(0, window.scrollY + rect.top - Math.round(window.innerHeight * 0.36));
    window.scrollTo({ top: topY, behavior: smooth ? "smooth" : "auto" });
    setTimeout(() => target.classList.remove("__diff_focus"), 1600);
  }

  const JUMP_DIFF_KEY = "live_jump_to_diff";
  const shouldJumpToDiff = sessionStorage.getItem(JUMP_DIFF_KEY) === "1" || (params.has("rev") && params.get("rev") !== "clean");
  sessionStorage.removeItem(JUMP_DIFF_KEY);

  document.querySelectorAll("a.hist-item").forEach((link) => {
    link.addEventListener("click", () => {
      const href = link.getAttribute("href") || "";
      if (href.includes("rev=clean") || link.dataset.isRoot === "1") sessionStorage.setItem(SCROLL_KEY, String(window.scrollY));
      else sessionStorage.setItem(JUMP_DIFF_KEY, "1");
    });
  });

  const isDiffView = params.get("rev") !== "clean" && diffHunks.length > 0;
  if (isDiffView && diffNavEl) {
    diffNavEl.classList.add("visible");
    diffNavLabelEl.textContent = `1 / ${diffHunks.length}`;
    diffPrevBtn.addEventListener("click", () => jumpToDiff(activeDiffIdx - 1, true));
    diffNextBtn.addEventListener("click", () => jumpToDiff(activeDiffIdx + 1, true));
  }

  const activeHistItem = document.querySelector("a.hist-item.active");
  if (activeHistItem && isDiffView) {
    activeHistItem.addEventListener("click", (e) => {
      e.preventDefault();
      sessionStorage.removeItem(JUMP_DIFF_KEY);
      jumpToDiff(activeDiffIdx + 1, true);
    });
  }

  requestAnimationFrame(() => {
    flushPendingToast();
    if (restoredScrollY !== null) window.scrollTo(0, restoredScrollY);
    else if (shouldJumpToDiff && diffHunks.length) jumpToDiff(0, true);
    requestAnimationFrame(() => document.body.classList.add("__ui_ready"));
  });
})();
</script>
"""

def tokenize_html(fragment: str):
    return re.findall(r"<[^>]+>|&(?:#[0-9]+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);|[A-Za-z0-9'’\-]+|\s+|[^\sA-Za-z0-9<&]+", fragment)


def wrap_contiguous(tokens, tag_name, cls):
    out = []
    buf = []

    def flush():
        if not buf:
            return
        chunk = "".join(buf)
        if chunk.strip():
            out.append(f'<{tag_name} class="{cls}">{chunk}</{tag_name}>')
        else:
            out.append(chunk)
        buf.clear()

    for tok in tokens:
        if tok.startswith("<") and tok.endswith(">"):
            flush()
            if tag_name == "ins":
                out.append(tok)
        else:
            buf.append(tok)
    flush()
    return "".join(out)


def build_diff_html(prev_html: str, curr_html: str):
    m_prev = re.search(r"(<main[^>]*>)(.*?)(</main>)", prev_html, re.S)
    m_curr = re.search(r"(<main[^>]*>)(.*?)(</main>)", curr_html, re.S)
    if not m_prev or not m_curr:
        return curr_html, "Updated"

    old_toks = tokenize_html(m_prev.group(2))
    new_toks = tokenize_html(m_curr.group(2))
    sm = difflib.SequenceMatcher(None, old_toks, new_toks, autojunk=False)
    pieces = []
    preview_words = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            pieces.append("".join(new_toks[j1:j2]))
        elif op == "insert":
            chunk = new_toks[j1:j2]
            pieces.append(wrap_contiguous(chunk, "ins", "__diff_add"))
            if len(preview_words) < 6:
                preview_words.extend(t for t in chunk if not t.startswith("<") and t.strip())
        elif op == "delete":
            chunk = old_toks[i1:i2]
            pieces.append(wrap_contiguous(chunk, "del", "__diff_del"))
            if len(preview_words) < 6:
                preview_words.extend(t for t in chunk if not t.startswith("<") and t.strip())
        elif op == "replace":
            pieces.append(wrap_contiguous(old_toks[i1:i2], "del", "__diff_del"))
            chunk = new_toks[j1:j2]
            pieces.append(wrap_contiguous(chunk, "ins", "__diff_add"))
            if len(preview_words) < 6:
                preview_words.extend(t for t in chunk if not t.startswith("<") and t.strip())

    summary = " ".join(preview_words[:6]).strip()
    if len(summary) > 34:
        summary = summary[:31] + "…"
    diff_main = m_curr.group(1) + "".join(pieces) + m_curr.group(3)
    return curr_html[: m_curr.start()] + diff_main + curr_html[m_curr.end() :], (summary or "Style / layout tweak")


def format_commit_time(unix_ts: int) -> str:
    dt = datetime.fromtimestamp(unix_ts)
    t_str = dt.strftime("%I:%M %p").lstrip("0")
    if dt.date() == datetime.now().date():
        return t_str
    return f"{dt.strftime('%b %d')}, {t_str}"


def resolve_target(project_arg: str):
    p = Path(project_arg).expanduser().resolve()
    if p.is_file():
        return p.parent, p
    idx = p / "index.html"
    if idx.exists():
        return p, idx
    htmls = sorted(p.glob("*.html"))
    if htmls:
        return p, htmls[0]
    return p, idx


UTILITIES_HTML = """<div id="__page_utilities">
    <button type="button" id="__spotlight_trigger" aria-label="Open search and commands" aria-keyshortcuts="Control+K Meta+K Control+Space" data-dg-tooltip="Open search and commands">
      <svg class="__dg_icon __dg_icon-15" aria-hidden="true" focusable="false"><use href="#__lucide-search"></use></svg>
    </button>
    <button type="button" id="__mat_dark_btn" data-theme-mode="device" aria-label="Theme: Device (click for Light)" data-dg-tooltip="Theme: Device (click for Light)">
      <svg class="__dg_icon __dg_icon-17" aria-hidden="true" focusable="false"><use href="#__lucide-monitor"></use></svg>
    </button>
  </div>"""

PROJ_BAR_LABEL_HTML = '<span id="__proj_bar_label" class="__bar_label">Assignments</span>'

TOP_BAR_LABEL_HTML = '<span id="__top_bar_label" class="__bar_label">Files</span>'


class ProjectContext:
    def __init__(self, pid: str, title: str, target_dir: Path, target_file: Path, icon: str | None = None):
        self.pid = pid
        self.title = title
        self.target_dir = target_dir
        self.target_file = target_file
        self.comments_file = target_dir / "comments.json"
        self.icon = pick_tab_icon(title, pid, target_file.name, explicit_icon=icon, default_icon="folder")
        self.git_enabled = False
        self.state = {
            "version": None,
            "html_mtime": None,
            "comments_mtime": None,
            "materials_sig": None,
            "git_head": None,
            "history": [],
            "commit_cache": {},
            "comments": [],
        }

    @property
    def api_base(self) -> str:
        return f"/p/{urllib.parse.quote(self.pid)}" if MULTI_PROJECT_MODE else ""

    @property
    def page_url(self) -> str:
        return f"{self.api_base}/" if MULTI_PROJECT_MODE else "/"

    def materials_signature(self) -> str:
        mat_dir = self.target_dir / "materials"
        if not mat_dir.is_dir():
            return ""
        parts = []
        for p in sorted(mat_dir.iterdir()):
            if p.is_file():
                try:
                    parts.append(f"{p.name}:{p.stat().st_mtime_ns}")
                except OSError:
                    pass
        return "|".join(parts)

    def make_version_locked(self) -> str:
        st = self.state
        return (
            f"{BOOT_ID}-{PROJECTS_CONFIG_VER}-{st['html_mtime']}-"
            f"{st['comments_mtime']}-{st['materials_sig']}-{st['git_head']}"
        )

    def run_git(self, *git_args, check=False):
        return subprocess.run(
            ["git", "-C", str(self.target_dir), *git_args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=check,
        )

    def ensure_git_repo(self):
        if not shutil.which("git"):
            self.git_enabled = False
            return
        if (self.target_dir / ".git").exists():
            self.git_enabled = True
            return
        try:
            if self.target_dir.resolve().is_relative_to(BASE_DIR.resolve()):
                self.git_enabled = False
                return
        except Exception:
            pass
        self.target_dir.mkdir(parents=True, exist_ok=True)
        res = self.run_git("init")
        self.git_enabled = (res.returncode == 0)

    def git_head_hash(self) -> str:
        if not self.git_enabled:
            return ""
        res = self.run_git("rev-parse", "HEAD")
        return res.stdout.strip() if res.returncode == 0 else ""

    def commit_target_locked(self, summary: str) -> bool:
        if not self.git_enabled or not self.target_file.exists():
            return False
        fname = self.target_file.name
        self.run_git("add", "--", fname)
        st = self.run_git("status", "--porcelain", "--", fname)
        if not st.stdout.strip():
            return False
        cfg_args = []
        if self.run_git("config", "user.name").returncode != 0:
            cfg_args.extend(["-c", f"user.name={DEFAULT_AUTHOR}"])
        if self.run_git("config", "user.email").returncode != 0:
            cfg_args.extend(["-c", "user.email=live-doc-server@localhost"])
        msg = (summary or "Updated").replace("\n", " ").strip()
        res = self.run_git(*cfg_args, "commit", "-m", msg, "--", fname)
        return res.returncode == 0

    def load_git_history_locked(self):
        if not self.git_enabled:
            return
        fname = self.target_file.name
        res = self.run_git("log", "--reverse", "--format=%H%x1f%h%x1f%at%x1f%s", "--", fname)
        if res.returncode != 0:
            self.state["history"] = []
            self.state["git_head"] = ""
            return
        cache = self.state["commit_cache"]
        loaded = []
        for idx, line in enumerate(res.stdout.splitlines()):
            if not line.strip():
                continue
            parts = line.split("\x1f", 3)
            if len(parts) != 4:
                continue
            full_hash, short_hash, ts_str, subject = parts
            prev_hash = loaded[-1]["hash"] if loaded else ""
            cache_key = f"{full_hash}:{prev_hash}"
            if cache_key in cache:
                entry = cache[cache_key]
            else:
                show = self.run_git("show", f"{full_hash}:{fname}")
                if show.returncode != 0:
                    continue
                doc_html = show.stdout
                if idx == 0:
                    diff_html = doc_html
                else:
                    diff_html, _ = build_diff_html(loaded[-1]["html"], doc_html)
                try:
                    time_label = format_commit_time(int(ts_str))
                except ValueError:
                    time_label = ""
                entry = {
                    "id": short_hash,
                    "hash": full_hash,
                    "short": short_hash,
                    "is_root": (idx == 0),
                    "time": time_label,
                    "html": doc_html,
                    "diff_html": diff_html,
                    "summary": subject or ("Initial snapshot" if idx == 0 else "Updated"),
                }
                cache[cache_key] = entry
            loaded.append(entry)
        self.state["history"] = loaded
        self.state["git_head"] = loaded[-1]["hash"] if loaded else ""

    def save_comments_locked(self):
        payload = json.dumps(self.state["comments"], indent=2, ensure_ascii=False) + "\n"
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self.comments_file.parent),
                prefix=".comments.",
                suffix=".tmp",
                delete=False,
            ) as tf:
                tf.write(payload)
                tf.flush()
                os.fsync(tf.fileno())
                tmp_path = Path(tf.name)
            os.replace(tmp_path, self.comments_file)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        self.state["comments_mtime"] = self.comments_file.stat().st_mtime_ns
        self.state["version"] = self.make_version_locked()
        COND.notify_all()

    def refresh_state(self) -> bool:
        html_mtime = self.target_file.stat().st_mtime_ns if self.target_file.exists() else 0
        comments_mtime = self.comments_file.stat().st_mtime_ns if self.comments_file.exists() else 0
        mat_sig = self.materials_signature()
        cur_head = self.git_head_hash() if self.git_enabled else ""

        with LOCK:
            st = self.state
            changed = False
            if self.git_enabled and cur_head != (st["git_head"] or ""):
                self.load_git_history_locked()
                changed = True

            if html_mtime and st["html_mtime"] != html_mtime:
                new_html = self.target_file.read_text(encoding="utf-8")
                hist = st["history"]
                if self.git_enabled:
                    if not hist:
                        if self.commit_target_locked("Initial snapshot"):
                            self.load_git_history_locked()
                            changed = True
                    elif new_html != hist[-1]["html"]:
                        _, summary = build_diff_html(hist[-1]["html"], new_html)
                        if self.commit_target_locked(summary):
                            self.load_git_history_locked()
                            changed = True
                else:
                    if not hist:
                        hist.append({
                            "id": "0",
                            "hash": "0",
                            "short": "Baseline",
                            "is_root": True,
                            "time": datetime.now().strftime("%I:%M %p").lstrip("0"),
                            "html": new_html,
                            "diff_html": new_html,
                            "summary": "Initial snapshot",
                        })
                    elif new_html != hist[-1]["html"]:
                        diff_html, summary = build_diff_html(hist[-1]["html"], new_html)
                        eid = str(len(hist))
                        hist.append({
                            "id": eid,
                            "hash": eid,
                            "short": f"Edit #{eid}",
                            "is_root": False,
                            "time": datetime.now().strftime("%I:%M %p").lstrip("0"),
                            "html": new_html,
                            "diff_html": diff_html,
                            "summary": summary,
                        })
                        changed = True
                st["html_mtime"] = html_mtime

            if st["comments_mtime"] != comments_mtime:
                if self.comments_file.exists():
                    try:
                        st["comments"] = json.loads(self.comments_file.read_text(encoding="utf-8"))
                    except Exception:
                        pass
                else:
                    st["comments"] = []
                if st["comments_mtime"] is not None:
                    changed = True
                st["comments_mtime"] = comments_mtime

            if st["materials_sig"] != mat_sig:
                if st["materials_sig"] is not None:
                    changed = True
                st["materials_sig"] = mat_sig

            new_ver = self.make_version_locked()
            if st["version"] != new_ver:
                st["version"] = new_ver
                if changed:
                    COND.notify_all()
            return changed

    def load_materials(self):
        mat_dir = self.target_dir / "materials"
        if not mat_dir.is_dir():
            return []
        mat_resolved = mat_dir.resolve()
        allowed = {".pdf", ".html", ".htm", ".md", ".txt"}
        tabs_file = mat_dir / "tabs.json"
        entries = []
        prefix = self.api_base
        if tabs_file.is_file():
            try:
                raw_tabs = json.loads(tabs_file.read_text(encoding="utf-8"))
                if isinstance(raw_tabs, list):
                    for item in raw_tabs:
                        if not isinstance(item, dict):
                            continue
                        fname = str(item.get("file") or "").strip()
                        if not fname:
                            continue
                        cand = (mat_resolved / fname).resolve()
                        if cand.is_relative_to(mat_resolved) and cand.is_file() and cand.suffix.lower() in allowed:
                            tid = str(item.get("id") or re.sub(r"[^a-z0-9]+", "-", cand.stem.lower()).strip("-"))
                            title = str(item.get("title") or cand.stem).strip()
                            icon = pick_tab_icon(title, tid, fname, explicit_icon=item.get("icon"))
                            entries.append({
                                "id": tid,
                                "title": title,
                                "file": fname,
                                "icon": icon,
                                "url": f"{prefix}/materials/{urllib.parse.quote(fname)}",
                                "kind": "pdf" if cand.suffix.lower() == ".pdf" else "html",
                            })
            except Exception:
                entries = []
        if not entries:
            for cand in sorted(mat_dir.iterdir()):
                if cand.is_file() and cand.suffix.lower() in allowed:
                    stem = re.sub(r"^\d+[-_ ]*", "", cand.stem)
                    title = stem.replace("-", " ").replace("_", " ").strip().title() or cand.name
                    tid = re.sub(r"[^a-z0-9]+", "-", cand.stem.lower()).strip("-") or cand.name
                    icon = pick_tab_icon(title, tid, cand.name)
                    entries.append({
                        "id": tid,
                        "title": title,
                        "file": cand.name,
                        "icon": icon,
                        "url": f"{prefix}/materials/{urllib.parse.quote(cand.name)}",
                        "kind": "pdf" if cand.suffix.lower() == ".pdf" else "html",
                    })
        return entries

    def render_page(self, rev_param: str):
        with LOCK:
            hist = list(self.state["history"])
            comments = list(self.state["comments"])
            version = self.state["version"] or "0-0"
            projects_snapshot = list(PROJECTS)
        if not hist:
            return "<html><head><link rel=\"icon\" type=\"image/svg+xml\" href=\"/favicon.svg\"></head><body><p>Target HTML file not found.</p></body></html>"

        latest_id = hist[-1]["id"]
        if rev_param == "clean":
            active_key = "clean"
            html_out = hist[-1]["html"]
        elif rev_param:
            rv = rev_param.strip().lower()
            entry = next(
                (h for h in hist if h["id"].lower() == rv or h["hash"].lower().startswith(rv)),
                hist[-1],
            )
            active_key = entry["id"]
            html_out = entry["diff_html"]
        else:
            active_key = latest_id
            html_out = hist[-1]["diff_html"]

        items = []
        base_url = self.page_url
        clean_is_active = (active_key == "clean")
        clean_cls = "hist-item active" if clean_is_active else "hist-item"
        clean_aria = ' aria-current="page"' if clean_is_active else ""
        items.append(
            f'<li><a class="{clean_cls}" href="{base_url}?rev=clean"{clean_aria}><strong>Clean View</strong>'
            f'<span class="hist-meta">No diff highlights</span></a></li>'
        )
        for h in reversed(hist):
            is_act = (active_key == h["id"])
            cls = "hist-item active" if is_act else "hist-item"
            aria_cur = ' aria-current="page"' if is_act else ""
            label = html.escape(h["short"])
            href = base_url if h["id"] == latest_id else f"{base_url}?rev={urllib.parse.quote(h['id'])}"
            root_attr = ' data-is-root="1"' if h.get("is_root") else ""
            items.append(
                f'<li><a class="{cls}" href="{href}"{root_attr}{aria_cur}><strong class="hist-hash">{label}</strong>'
                f'<span class="hist-meta">{html.escape(h["time"])} &middot; {html.escape(h["summary"])}</span></a></li>'
            )

        materials = self.load_materials()
        tab_buttons = [
            f'<button type="button" class="top-tab" role="tab" aria-selected="false" tabindex="-1" data-tab="{html.escape(m["id"], quote=True)}">'
            f'{html.escape(m["title"])}</button>'
            for m in materials
        ]

        if MULTI_PROJECT_MODE:
            proj_buttons = []
            proj_meta = []
            for p in projects_snapshot:
                is_cur = (p.pid == self.pid)
                p_cls = "proj-tab active" if is_cur else "proj-tab"
                p_sel = "true" if is_cur else "false"
                p_tab = "0" if is_cur else "-1"
                p_url = p.page_url
                proj_buttons.append(
                    f'<button type="button" class="{p_cls}" role="tab" aria-selected="{p_sel}" tabindex="{p_tab}" '
                    f'data-project="{html.escape(p.pid, quote=True)}" data-url="{html.escape(p_url, quote=True)}">'
                    f'{html.escape(p.title)}</button>'
                )
                p_mats = [
                    {"id": m["id"], "title": m["title"], "url": m["url"]}
                    for m in p.load_materials()
                ]
                proj_meta.append({"id": p.pid, "title": p.title, "icon": p.icon, "url": p_url, "materials": p_mats})
            project_bar_html = (
                '<nav id="__project_bar" aria-label="Projects">'
                f'  {PROJ_BAR_LABEL_HTML}'
                '  <div id="__project_tablist" role="tablist" aria-label="Projects">\n    '
                + "\n    ".join(proj_buttons)
                + '\n  </div>\n  '
                + UTILITIES_HTML
                + '\n</nav>\n'
                + '<nav id="__proj_preview_bar" aria-hidden="true" aria-label="Project resource preview">'
                + '  <span id="__proj_preview_label"></span>'
                + '  <div id="__proj_preview_list"></div>'
                + '</nav>'
            )
            top_utilities_html = ""
            projbar_height = "44px"
        else:
            proj_meta = []
            project_bar_html = ""
            top_utilities_html = UTILITIES_HTML
            projbar_height = "0px"

        materials_json = json.dumps(materials, ensure_ascii=False).replace("</", "<\\/")
        comments_json = json.dumps(comments, ensure_ascii=False).replace("</", "<\\/")
        projects_json = json.dumps(proj_meta, ensure_ascii=False).replace("</", "<\\/")
        injected = (
            UI_INJECT_TEMPLATE
            .replace("__PROJBAR_HEIGHT__", projbar_height)
            .replace("__PROJECT_BAR_HTML__", project_bar_html)
            .replace("__TOP_BAR_ICON_HTML__", TOP_BAR_LABEL_HTML)
            .replace("__TOP_UTILITIES_HTML__", top_utilities_html)
            .replace("__TOP_TAB_BUTTONS__", "\n    ".join(tab_buttons))
            .replace("__MATERIALS_JSON__", materials_json)
            .replace("__PROJECTS_JSON__", projects_json)
            .replace("__PROJECT_ID_JSON__", json.dumps(self.pid if MULTI_PROJECT_MODE else "", ensure_ascii=False))
            .replace("__API_BASE_JSON__", json.dumps(self.api_base, ensure_ascii=False))
            .replace("__SIDEBAR_ITEMS__", "\n  ".join(items))
            .replace("__PAGE_VERSION__", version)
            .replace("__COMMENTS_JSON__", comments_json)
            .replace("__DEFAULT_AUTHOR__", html.escape(DEFAULT_AUTHOR, quote=True))
            .replace("__DEFAULT_AUTHOR_JSON__", json.dumps(DEFAULT_AUTHOR, ensure_ascii=False))
        )

        favicon_tag = '<link rel="icon" type="image/svg+xml" href="/favicon.svg">'
        if "</head>" in html_out:
            if 'rel="icon"' not in html_out and "rel='icon'" not in html_out:
                html_out = html_out.replace("</head>", f"  {favicon_tag}\n</head>", 1)
        else:
            html_out = favicon_tag + "\n" + html_out

        if "</body>" in html_out:
            return html_out.replace("</body>", injected + "</body>", 1)
        return html_out + injected


def load_projects_config(config_path: Path, initial: bool = False) -> bool:
    global PROJECTS_CONFIG_MTIME, PROJECTS_CONFIG_VER, PROJECTS, PROJECTS_BY_ID
    try:
        mtime = config_path.stat().st_mtime_ns
    except OSError:
        return False
    if not initial and mtime == PROJECTS_CONFIG_MTIME:
        return False
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception as exc:
        if initial:
            raise RuntimeError(f"Failed to read projects config {config_path}: {exc}") from exc
        return False
    items = raw.get("projects") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        if initial:
            raise RuntimeError(f"Invalid projects config {config_path}: expected a JSON list")
        return False

    base_dir = config_path.parent.resolve()
    existing_by_key = {
        (p.pid, p.target_file.resolve()): p for p in PROJECTS
    }
    new_list = []
    new_by_id = {}
    seen_ids = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_path = str(item.get("path") or item.get("dir") or item.get("target") or "").strip()
        if not raw_path:
            continue
        p_path = Path(raw_path).expanduser()
        if not p_path.is_absolute():
            p_path = (base_dir / p_path).resolve()
        else:
            p_path = p_path.resolve()
        t_dir, t_file = resolve_target(str(p_path))
        title = str(item.get("title") or t_dir.name).strip() or t_dir.name
        raw_id = str(item.get("id") or re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or t_dir.name.lower())
        pid = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw_id).strip("-") or "project"
        base_pid = pid
        suffix = 2
        while pid in seen_ids:
            pid = f"{base_pid}-{suffix}"
            suffix += 1
        seen_ids.add(pid)
        icon = item.get("icon")
        key = (pid, t_file.resolve())
        ctx = existing_by_key.get(key)
        if ctx is not None:
            ctx.title = title
            ctx.icon = pick_tab_icon(title, pid, t_file.name, explicit_icon=icon, default_icon="folder")
        else:
            ctx = ProjectContext(pid, title, t_dir, t_file, icon=icon)
            ctx.ensure_git_repo()
            with LOCK:
                ctx.load_git_history_locked()
            ctx.refresh_state()
        new_list.append(ctx)
        new_by_id[pid] = ctx

    if not new_list:
        if initial:
            raise RuntimeError(f"Projects config {config_path} has no valid project entries")
        return False

    with LOCK:
        PROJECTS_CONFIG_MTIME = mtime
        PROJECTS_CONFIG_VER += 1
        PROJECTS = new_list
        PROJECTS_BY_ID = new_by_id
        for p in PROJECTS:
            p.state["version"] = p.make_version_locked()
        COND.notify_all()
    return True


def get_default_project() -> ProjectContext:
    with LOCK:
        return PROJECTS[0]


def resolve_request_project(path: str):
    if MULTI_PROJECT_MODE:
        m = re.match(r"^/p/([^/]+)(/.*)?$", path)
        if m:
            pid = urllib.parse.unquote(m.group(1))
            sub = m.group(2) if m.group(2) is not None else ""
            with LOCK:
                proj = PROJECTS_BY_ID.get(pid)
            return proj, sub
    return get_default_project(), path


def refresh_all_projects():
    if PROJECTS_CONFIG_FILE is not None:
        load_projects_config(PROJECTS_CONFIG_FILE, initial=False)
    with LOCK:
        projs = list(PROJECTS)
    for p in projs:
        p.refresh_state()


def watcher():
    warned_mtime = None
    while not RESTART_EVENT.is_set():
        try:
            refresh_all_projects()
            if SCRIPT_PATH.exists():
                cur_mtime = SCRIPT_PATH.stat().st_mtime_ns
                if cur_mtime != SCRIPT_MTIME:
                    try:
                        compile(SCRIPT_PATH.read_text(encoding="utf-8"), str(SCRIPT_PATH), "exec")
                    except SyntaxError as exc:
                        if warned_mtime != cur_mtime:
                            print(f"SyntaxError in {SCRIPT_PATH.name} ({exc}); waiting to restart...", flush=True)
                            warned_mtime = cur_mtime
                    else:
                        print(f"Code change detected in {SCRIPT_PATH.name} - restarting...", flush=True)
                        RESTART_EVENT.set()
                        with LOCK:
                            COND.notify_all()
                        if HTTPD is not None:
                            HTTPD.shutdown()
                        return
        except Exception:
            pass
        time.sleep(0.15)


PDF_VIEWER_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__PDF_TITLE__</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf_viewer.min.css">
<style>
  @import url("https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans:wght@400;500;600;700&display=swap");
  :root,
  html[data-theme="light"] {
    color-scheme: light;
    --canvas: #ecefec;
    --surface: #f7f8f5;
    --surface-raised: #ffffff;
    --ink: #172027;
    --ink-strong: #0a0d0f;
    --muted: #536168;
    --line: #c8d1d0;
    --line-strong: #9dacab;
    --focus: #005fcc;
    --accent: #006f7c;
    --sel-bg: rgba(0, 111, 124, 0.22);
    --ui: "IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    --mono: "IBM Plex Mono", Consolas, monospace;
    --radius: 6px;
    --radius-sm: 4px;
  }
  html[data-theme="dark"],
  html.dark,
  body.dark {
    color-scheme: dark;
    --canvas: #080b0d;
    --surface: #11171b;
    --surface-raised: #151d21;
    --ink: #dbe3e6;
    --ink-strong: #f3f6f5;
    --muted: #849094;
    --line: #263137;
    --line-strong: #3a4a51;
    --focus: #9cc8ff;
    --accent: #62c8d8;
    --sel-bg: rgba(98, 200, 216, 0.28);
  }
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    background: var(--canvas);
    color: var(--ink);
    font-family: var(--ui);
    font-size: 14px;
    overflow: hidden;
  }
  :focus-visible {
    outline: 2px solid var(--focus);
    outline-offset: 2px;
  }
  .icon-sprite { position: absolute; width: 0; height: 0; overflow: hidden; }
  .icon {
    width: 15px; height: 15px; fill: none; stroke: currentColor;
    stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; flex: 0 0 auto;
  }
  #toolbar {
    height: 44px;
    background: var(--surface);
    border-bottom: 1px solid var(--line);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 0 12px;
    user-select: none;
    position: relative;
    z-index: 10;
  }
  .tb-group { display: flex; align-items: center; gap: 4px; }
  .tb-btn, .tb-link {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    height: 30px;
    min-width: 30px;
    padding: 0 8px;
    background: transparent;
    color: var(--muted);
    border: 1px solid transparent;
    border-radius: var(--radius);
    font-family: var(--ui);
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    text-decoration: none;
    transition: background-color 120ms ease, color 120ms ease, transform 80ms ease;
  }
  .tb-btn:hover, .tb-link:hover {
    background: var(--surface-raised);
    color: var(--ink-strong);
  }
  .tb-btn:active, .tb-link:active { transform: scale(0.98); }
  .tb-btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .tb-btn.active {
    background: var(--surface-raised);
    color: var(--ink-strong);
    font-weight: 600;
  }
  #page_input {
    width: 48px;
    height: 30px;
    padding: 0 6px;
    text-align: center;
    background: var(--surface-raised);
    color: var(--ink-strong);
    border: 1px solid transparent;
    border-radius: var(--radius);
    font-family: var(--mono);
    font-size: 12.5px;
    font-variant-numeric: tabular-nums;
  }
  #page_input::-webkit-inner-spin-button,
  #page_input::-webkit-outer-spin-button { -webkit-appearance: none; margin: 0; }
  #page_count, #zoom_label {
    color: var(--muted);
    font-family: var(--mono);
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }
  #zoom_label { min-width: 48px; text-align: center; color: var(--ink); }
  #viewer_scroll {
    height: calc(100% - 44px);
    overflow: auto;
    padding: 20px 16px 36px;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 16px;
  }
  .pdf-page {
    position: relative;
    background: #ffffff;
    border: 1px solid var(--line);
    border-radius: 2px;
    flex-shrink: 0;
    overflow: hidden;
  }
  body.dark .pdf-page { background: #11171b; border-color: var(--line); }
  .pdf-page canvas { display: block; width: 100%; height: 100%; }
  body.dark .pdf-page canvas { filter: invert(0.92) hue-rotate(180deg) brightness(0.94) contrast(0.96); }
  .pdf-page .textLayer { position: absolute; inset: 0; line-height: 1; opacity: 1; }
  .pdf-page .textLayer ::selection { background: var(--sel-bg); color: transparent; }
  .pdf-page .annot-layer { position: absolute; inset: 0; pointer-events: none; }
  .pdf-page .annot-layer a { position: absolute; pointer-events: auto; display: block; border-radius: 2px; }
  .pdf-page .annot-layer a:hover { background: rgba(0, 111, 124, 0.14); }
  #status_msg { margin: 48px auto; padding: 14px 18px; color: var(--muted); font-size: 13.5px; text-align: center; max-width: 520px; }
  #status_msg a { color: var(--accent); }
  #fallback_frame { width: 100%; height: calc(100% - 44px); border: 0; display: none; background: #ffffff; }
  body.dark #fallback_frame { filter: invert(0.92) hue-rotate(180deg) brightness(0.94); }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { transition-duration: 0.01ms !important; }
  }
</style>
</head>
<body>
<!-- Lucide icons; ISC license in LUCIDE-LICENSE.txt. -->
<svg class="icon-sprite" aria-hidden="true" focusable="false">
  <defs>
    <symbol id="lucide-chevron-left" viewBox="0 0 24 24"><path d="m15 18-6-6 6-6"></path></symbol>
    <symbol id="lucide-chevron-right" viewBox="0 0 24 24"><path d="m9 18 6-6-6-6"></path></symbol>
    <symbol id="lucide-minus" viewBox="0 0 24 24"><path d="M5 12h14"></path></symbol>
    <symbol id="lucide-plus" viewBox="0 0 24 24"><path d="M5 12h14"></path><path d="M12 5v14"></path></symbol>
    <symbol id="lucide-external-link" viewBox="0 0 24 24"><path d="M15 3h6v6"></path><path d="M10 14 21 3"></path><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path></symbol>
    <symbol id="lucide-sun" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"></circle><path d="M12 2v2"></path><path d="M12 20v2"></path><path d="m4.93 4.93 1.41 1.41"></path><path d="m17.66 17.66 1.41 1.41"></path><path d="M2 12h2"></path><path d="M20 12h2"></path><path d="m6.34 17.66-1.41 1.41"></path><path d="m19.07 4.93-1.41 1.41"></path></symbol>
    <symbol id="lucide-moon" viewBox="0 0 24 24"><path d="M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401"></path></symbol>
  </defs>
</svg>
<div id="toolbar">
  <div class="tb-group">
    <button type="button" class="tb-btn" id="prev_btn" aria-label="Previous page" title="Previous page">
      <svg class="icon" aria-hidden="true" focusable="false"><use href="#lucide-chevron-left"></use></svg>
    </button>
    <input type="number" id="page_input" min="1" value="1" aria-label="Page number">
    <span id="page_count">/ -</span>
    <button type="button" class="tb-btn" id="next_btn" aria-label="Next page" title="Next page">
      <svg class="icon" aria-hidden="true" focusable="false"><use href="#lucide-chevron-right"></use></svg>
    </button>
  </div>
  <div class="tb-group">
    <button type="button" class="tb-btn" id="zoom_out_btn" aria-label="Zoom out" title="Zoom out">
      <svg class="icon" aria-hidden="true" focusable="false"><use href="#lucide-minus"></use></svg>
    </button>
    <button type="button" class="tb-btn" id="zoom_label" title="Reset to fit width">Fit</button>
    <button type="button" class="tb-btn" id="zoom_in_btn" aria-label="Zoom in" title="Zoom in">
      <svg class="icon" aria-hidden="true" focusable="false"><use href="#lucide-plus"></use></svg>
    </button>
    <button type="button" class="tb-btn" id="fit_btn" title="Fit page width">Fit</button>
  </div>
  <div class="tb-group">
    <button type="button" class="tb-btn" id="theme_flip_btn" aria-pressed="false" title="Switch resource to opposite of site theme">
      <svg class="icon" id="theme_flip_icon" aria-hidden="true" focusable="false"><use href="#lucide-sun"></use></svg>
      <span id="theme_flip_label">Light</span>
    </button>
    <a class="tb-link" id="raw_link" href="__PDF_SRC__" target="_blank" rel="noopener" title="Open raw PDF in new tab">
      <svg class="icon" aria-hidden="true" focusable="false"><use href="#lucide-external-link"></use></svg>
      <span>Raw</span>
    </a>
  </div>
</div>
<div id="viewer_scroll"><div id="status_msg">Loading PDF...</div></div>
<iframe id="fallback_frame"></iframe>
<script src="https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js"></script>
<script>
(() => {
  const PDF_URL = __PDF_SRC_JSON__;
  const DARK_KEY = "live_mat_dark";
  const WORKER_CDN = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js";
  const scrollEl = document.getElementById("viewer_scroll");
  const statusEl = document.getElementById("status_msg");
  const fallbackEl = document.getElementById("fallback_frame");
  const pageInput = document.getElementById("page_input");
  const pageCountEl = document.getElementById("page_count");
  const prevBtn = document.getElementById("prev_btn");
  const nextBtn = document.getElementById("next_btn");
  const zoomOutBtn = document.getElementById("zoom_out_btn");
  const zoomInBtn = document.getElementById("zoom_in_btn");
  const zoomLabel = document.getElementById("zoom_label");
  const fitBtn = document.getElementById("fit_btn");
  const themeFlipBtn = document.getElementById("theme_flip_btn");
  const themeFlipIcon = document.getElementById("theme_flip_icon");
  const themeFlipLabel = document.getElementById("theme_flip_label");
  const INVERT_KEY = `live_mat_invert:${PDF_URL}`;

  let siteDark = false;
  let invertTheme = false;
  try { invertTheme = localStorage.getItem(INVERT_KEY) === "1"; } catch (e) {}

  function applyEffectiveTheme() {
    const dark = invertTheme ? !siteDark : siteDark;
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    document.documentElement.classList.toggle("dark", dark);
    document.body.classList.toggle("dark", dark);
    if (themeFlipBtn) {
      themeFlipBtn.classList.toggle("active", invertTheme);
      themeFlipBtn.setAttribute("aria-pressed", invertTheme ? "true" : "false");
      const nextMode = dark ? "light" : "dark";
      const label = dark ? "Light" : "Dark";
      themeFlipBtn.title = invertTheme
        ? `Match site theme (${siteDark ? "dark" : "light"})`
        : `Switch resource to opposite of site theme (${nextMode})`;
      themeFlipBtn.setAttribute("aria-label", themeFlipBtn.title);
      if (themeFlipLabel) themeFlipLabel.textContent = label;
      if (themeFlipIcon) {
        const useEl = themeFlipIcon.querySelector("use");
        if (useEl) useEl.setAttribute("href", dark ? "#lucide-sun" : "#lucide-moon");
      }
    }
  }
  const pdfPrefersDark = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  function resolveSiteDark() {
    try {
      const saved = localStorage.getItem(DARK_KEY);
      if (saved === "dark" || saved === "1") return true;
      if (saved === "light" || saved === "0") return false;
    } catch (e) {}
    return !!(pdfPrefersDark && pdfPrefersDark.matches);
  }
  siteDark = resolveSiteDark();
  applyEffectiveTheme();
  if (themeFlipBtn) {
    themeFlipBtn.addEventListener("click", () => {
      invertTheme = !invertTheme;
      try {
        if (invertTheme) localStorage.setItem(INVERT_KEY, "1");
        else localStorage.removeItem(INVERT_KEY);
      } catch (e) {}
      applyEffectiveTheme();
    });
  }
  if (pdfPrefersDark && pdfPrefersDark.addEventListener) {
    pdfPrefersDark.addEventListener("change", (ev) => {
      let saved = null;
      try { saved = localStorage.getItem(DARK_KEY); } catch (e) {}
      if (saved === null || saved === "device") {
        siteDark = !!ev.matches;
        applyEffectiveTheme();
      }
    });
  }
  window.addEventListener("message", (ev) => {
    if (ev.origin !== window.location.origin) return;
    if (ev.data && ev.data.type === "live-mat-dark") {
      siteDark = !!ev.data.dark;
      applyEffectiveTheme();
    }
  });
  window.addEventListener("storage", (ev) => {
    if (ev.key === DARK_KEY) {
      siteDark = resolveSiteDark();
      applyEffectiveTheme();
    } else if (ev.key === INVERT_KEY) {
      invertTheme = ev.newValue === "1";
      applyEffectiveTheme();
    }
  });

  function showFallback(reason) {
    scrollEl.style.display = "none";
    fallbackEl.style.display = "block";
    fallbackEl.src = PDF_URL;
    if (reason) console.warn("PDF.js fallback:", reason);
  }
  if (typeof pdfjsLib === "undefined") { showFallback("pdfjsLib unavailable"); return; }
  try {
    const workerBlob = new Blob([`importScripts("${WORKER_CDN}");`], { type: "text/javascript" });
    pdfjsLib.GlobalWorkerOptions.workerSrc = URL.createObjectURL(workerBlob);
  } catch (e) {
    pdfjsLib.GlobalWorkerOptions.workerSrc = WORKER_CDN;
  }

  let pdfDoc = null, numPages = 0, currentPage = 1, fitMode = true, scale = 1.25, basePageWidth = 612, pages = [], io = null, renderGen = 0, textQueueRunning = false;
  function computeFitScale() {
    const avail = Math.min(1000, Math.max(260, scrollEl.clientWidth - 36));
    return Math.min(2.6, Math.max(0.4, avail / basePageWidth));
  }
  function updateControls() {
    pageInput.value = String(currentPage);
    pageCountEl.textContent = "/ " + numPages;
    prevBtn.disabled = currentPage <= 1;
    nextBtn.disabled = currentPage >= numPages;
    zoomLabel.textContent = Math.round(scale * 100) + "%";
    fitBtn.classList.toggle("active", fitMode);
  }
  function scrollToPage(num, behavior = "auto") {
    const idx = Math.max(1, Math.min(numPages, num)) - 1;
    const entry = pages[idx];
    if (!entry) return;
    currentPage = idx + 1;
    updateControls();
    entry.el.scrollIntoView({ behavior, block: "start" });
  }
  async function renderAnnotations(entry, page, viewport) {
    const layer = entry.annotLayer;
    layer.innerHTML = "";
    try {
      const anns = await page.getAnnotations({ intent: "display" });
      for (const ann of anns) {
        if (ann.subtype !== "Link" || !ann.rect) continue;
        const rect = viewport.convertToViewportRectangle(ann.rect);
        const x1 = Math.min(rect[0], rect[2]), y1 = Math.min(rect[1], rect[3]);
        const w = Math.abs(rect[2] - rect[0]), h = Math.abs(rect[3] - rect[1]);
        const a = document.createElement("a");
        a.style.left = x1 + "px"; a.style.top = y1 + "px"; a.style.width = w + "px"; a.style.height = h + "px";
        if (ann.url) { a.href = ann.url; a.target = "_blank"; a.rel = "noopener noreferrer"; a.title = ann.url; }
        else if (ann.dest) {
          a.href = "#";
          a.addEventListener("click", async (ev) => {
            ev.preventDefault();
            try {
              const dest = typeof ann.dest === "string" ? await pdfDoc.getDestination(ann.dest) : ann.dest;
              if (dest && dest[0]) scrollToPage((await pdfDoc.getPageIndex(dest[0])) + 1, "smooth");
            } catch (e) {}
          });
        } else continue;
        layer.appendChild(a);
      }
    } catch (e) {}
  }
  async function renderTextLayer(entry, page, viewport, gen) {
    if (entry.textGen === gen) return;
    entry.textGen = gen;
    entry.textLayer.innerHTML = "";
    entry.textLayer.style.setProperty("--scale-factor", String(viewport.scale));
    try {
      const task = pdfjsLib.renderTextLayer({ textContentSource: page.streamTextContent(), container: entry.textLayer, viewport, textDivs: [] });
      await task.promise;
    } catch (e) {}
  }
  async function renderPage(entry, gen) {
    if (!pdfDoc || entry.canvasGen === gen) return;
    if (entry.renderTask) { try { entry.renderTask.cancel(); } catch (e) {} entry.renderTask = null; }
    entry.canvasGen = gen;
    try {
      const page = await pdfDoc.getPage(entry.num);
      if (gen !== renderGen) return;
      const viewport = page.getViewport({ scale });
      const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
      entry.canvas.width = Math.floor(viewport.width * dpr);
      entry.canvas.height = Math.floor(viewport.height * dpr);
      entry.canvas.style.width = viewport.width + "px";
      entry.canvas.style.height = viewport.height + "px";
      const ctx = entry.canvas.getContext("2d", { alpha: false });
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const task = page.render({ canvasContext: ctx, viewport });
      entry.renderTask = task;
      await task.promise;
      if (gen !== renderGen) return;
      entry.renderTask = null;
      await Promise.all([renderTextLayer(entry, page, viewport, gen), renderAnnotations(entry, page, viewport)]);
    } catch (e) {
      if (e && e.name === "RenderingCancelledException") return;
      entry.canvasGen = -1;
    }
  }
  async function fillRemainingTextLayers(gen) {
    if (textQueueRunning || numPages > 60) return;
    textQueueRunning = true;
    try {
      for (const entry of pages) {
        if (gen !== renderGen) return;
        if (entry.textGen === gen) continue;
        const page = await pdfDoc.getPage(entry.num);
        if (gen !== renderGen) return;
        await renderTextLayer(entry, page, page.getViewport({ scale }), gen);
        await new Promise((r) => setTimeout(r, 10));
      }
    } catch (e) {} finally { textQueueRunning = false; }
  }
  let scrollRaf = null;
  function syncCurrentPageFromScroll() {
    scrollRaf = null;
    if (!pages.length) return;
    if (scrollEl.scrollTop + scrollEl.clientHeight >= scrollEl.scrollHeight - 6) {
      if (currentPage !== numPages) { currentPage = numPages; updateControls(); }
      return;
    }
    const vr = scrollEl.getBoundingClientRect();
    let bestPage = currentPage;
    let bestVis = -1;
    for (const entry of pages) {
      const r = entry.el.getBoundingClientRect();
      const vis = Math.max(0, Math.min(r.bottom, vr.bottom) - Math.max(r.top, vr.top));
      if (vis > bestVis) { bestVis = vis; bestPage = entry.num; }
    }
    if (bestVis > 0 && bestPage !== currentPage) { currentPage = bestPage; updateControls(); }
  }
  scrollEl.addEventListener("scroll", () => {
    if (!scrollRaf) scrollRaf = requestAnimationFrame(syncCurrentPageFromScroll);
  }, { passive: true });
  function observePages() {
    if (io) io.disconnect();
    io = new IntersectionObserver((entries) => {
      for (const e of entries) {
        const entry = pages[Number(e.target.dataset.page) - 1];
        if (entry && e.isIntersecting) renderPage(entry, renderGen);
      }
    }, { root: scrollEl, rootMargin: "900px 0px", threshold: 0 });
    for (const entry of pages) io.observe(entry.el);
    syncCurrentPageFromScroll();
  }
  async function relayout(preservePage) {
    if (!pdfDoc) return;
    const targetPage = preservePage ? currentPage : 1;
    renderGen += 1;
    const gen = renderGen;
    for (const entry of pages) {
      if (entry.renderTask) { try { entry.renderTask.cancel(); } catch (e) {} entry.renderTask = null; }
      entry.el.style.width = Math.floor(entry.baseW * scale) + "px";
      entry.el.style.height = Math.floor(entry.baseH * scale) + "px";
      entry.el.style.setProperty("--scale-factor", String(scale));
      entry.canvasGen = -1; entry.textGen = -1; entry.textLayer.innerHTML = ""; entry.annotLayer.innerHTML = "";
    }
    updateControls(); observePages();
    if (preservePage && targetPage > 1) pages[targetPage - 1].el.scrollIntoView({ block: "start" });
    setTimeout(() => fillRemainingTextLayers(gen), 450);
  }
  function setZoom(nextScale, isFit) {
    fitMode = !!isFit;
    scale = isFit ? computeFitScale() : Math.min(3.0, Math.max(0.4, nextScale));
    relayout(true);
  }
  prevBtn.addEventListener("click", () => scrollToPage(currentPage - 1, "smooth"));
  nextBtn.addEventListener("click", () => scrollToPage(currentPage + 1, "smooth"));
  pageInput.addEventListener("change", () => {
    const val = parseInt(pageInput.value, 10);
    if (!Number.isNaN(val)) scrollToPage(val, "smooth");
    else pageInput.value = String(currentPage);
  });
  zoomOutBtn.addEventListener("click", () => setZoom(scale - 0.15, false));
  zoomInBtn.addEventListener("click", () => setZoom(scale + 0.15, false));
  zoomLabel.addEventListener("click", () => setZoom(1.0, true));
  fitBtn.addEventListener("click", () => setZoom(1.0, true));
  window.addEventListener("keydown", (ev) => {
    const tag = (ev.target && ev.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || ev.ctrlKey || ev.metaKey) return;
    if (ev.key === "=" || ev.key === "+") { ev.preventDefault(); setZoom(scale + 0.15, false); }
    else if (ev.key === "-") { ev.preventDefault(); setZoom(scale - 0.15, false); }
    else if (ev.key === "0") { ev.preventDefault(); setZoom(1.0, true); }
  });
  let resizeTimer = null;
  new ResizeObserver(() => {
    if (!pdfDoc || !fitMode) return;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      const next = computeFitScale();
      if (Math.abs(next - scale) > 0.02) { scale = next; relayout(true); }
    }, 150);
  }).observe(scrollEl);
  (async () => {
    try {
      pdfDoc = await pdfjsLib.getDocument({ url: PDF_URL }).promise;
      numPages = pdfDoc.numPages;
      const firstPage = await pdfDoc.getPage(1);
      basePageWidth = firstPage.getViewport({ scale: 1 }).width || 612;
      scale = computeFitScale();
      scrollEl.innerHTML = ""; pages = [];
      for (let i = 1; i <= numPages; i++) {
        const p = i === 1 ? firstPage : await pdfDoc.getPage(i);
        const vp = p.getViewport({ scale: 1 });
        const el = document.createElement("div");
        el.className = "pdf-page"; el.dataset.page = String(i);
        el.style.width = Math.floor(vp.width * scale) + "px";
        el.style.height = Math.floor(vp.height * scale) + "px";
        el.style.setProperty("--scale-factor", String(scale));
        const canvas = document.createElement("canvas");
        const textLayer = document.createElement("div"); textLayer.className = "textLayer";
        const annotLayer = document.createElement("div"); annotLayer.className = "annot-layer";
        el.appendChild(canvas); el.appendChild(textLayer); el.appendChild(annotLayer);
        scrollEl.appendChild(el);
        pages.push({ num: i, el, canvas, textLayer, annotLayer, baseW: vp.width, baseH: vp.height, canvasGen: -1, textGen: -1, renderTask: null });
      }
      pageInput.max = String(numPages);
      updateControls(); observePages();
      setTimeout(() => fillRemainingTextLayers(renderGen), 450);
    } catch (err) {
      if (statusEl) statusEl.innerHTML = `Could not render with custom viewer. <a href="${PDF_URL}" target="_blank" rel="noopener">Open raw PDF</a>`;
      showFallback(err);
    }
  })();
})();
</script>
</body>
</html>
"""

class LiveHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def send_json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError as exc:
            raise ValueError("invalid content-length") from exc
        if length < 0:
            raise ValueError("invalid content-length")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid json") from exc
        if not isinstance(data, dict):
            raise ValueError("json object required")
        return data

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        raw_path = parsed.path

        if raw_path in ("/favicon.svg", "/favicon.ico"):
            data = SITE_FAVICON_SVG.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if PROJECTS_CONFIG_FILE is not None:
            load_projects_config(PROJECTS_CONFIG_FILE, initial=False)

        proj, path = resolve_request_project(raw_path)
        if proj is None:
            self.send_error(404)
            return
        if MULTI_PROJECT_MODE and path == "":
            loc = proj.page_url + (f"?{parsed.query}" if parsed.query else "")
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        proj.refresh_state()

        if path == "/__events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            with LOCK:
                seen = proj.state["version"]
            try:
                self.wfile.write(f"retry: 400\n\ndata: {seen}\n\n".encode("utf-8"))
                self.wfile.flush()
                while not RESTART_EVENT.is_set():
                    with LOCK:
                        COND.wait_for(lambda: proj.state["version"] != seen or RESTART_EVENT.is_set(), timeout=15)
                        if RESTART_EVENT.is_set():
                            break
                        if proj.state["version"] != seen:
                            seen = proj.state["version"]
                            self.wfile.write(f"data: {seen}\n\n".encode("utf-8"))
                            self.wfile.flush()
                        else:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        if path == "/__comments":
            with LOCK:
                self.send_json(proj.state["comments"])
            return

        if path == "/__pdf_viewer":
            qs = urllib.parse.parse_qs(parsed.query)
            raw_src = (qs.get("src") or [""])[0]
            expected_prefix = f"{proj.api_base}/materials/"
            if raw_src.startswith(expected_prefix):
                mat_sub = raw_src[len(proj.api_base):]
            elif raw_src.startswith("/materials/"):
                mat_sub = raw_src
            else:
                mat_sub = ""
            if not mat_sub.startswith("/materials/") or "\\" in raw_src:
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            rel = urllib.parse.unquote(mat_sub.lstrip("/"))
            mat_resolved = (proj.target_dir / "materials").resolve()
            candidate = (proj.target_dir.resolve() / rel).resolve()
            if (
                not candidate.is_relative_to(mat_resolved)
                or not candidate.is_file()
                or candidate.suffix.lower() != ".pdf"
            ):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            safe_src = f"{proj.api_base}/materials/" + urllib.parse.quote(candidate.relative_to(mat_resolved).as_posix())
            page_html = (
                PDF_VIEWER_TEMPLATE
                .replace("__PDF_TITLE__", html.escape(candidate.name, quote=True))
                .replace("__PDF_SRC__", html.escape(safe_src, quote=True))
                .replace("__PDF_SRC_JSON__", json.dumps(safe_src))
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(page_html)))
            self.end_headers()
            self.wfile.write(page_html)
            return

        if path == "/__export.git.zip":
            git_dir = proj.target_dir / ".git"
            if not proj.git_enabled or not git_dir.is_dir():
                self.send_json({"error": "No Git repository for this project"}, status=404)
                return
            slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", proj.target_dir.name or "document").strip("-") or "document"
            tmp_zip = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
                    tmp_zip = Path(tf.name)
                with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    if proj.target_file.is_file():
                        zf.write(proj.target_file, arcname=f"{slug}/{proj.target_file.name}")
                    for root, _, files in os.walk(git_dir):
                        for fn in files:
                            fp = Path(root) / fn
                            rel_p = fp.relative_to(proj.target_dir)
                            zf.write(fp, arcname=f"{slug}/{rel_p.as_posix()}")
                zip_bytes = tmp_zip.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="{slug}-git.zip"')
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(zip_bytes)))
                self.end_headers()
                self.wfile.write(zip_bytes)
            except Exception as exc:
                self.send_json({"error": str(exc)}, status=500)
            finally:
                if tmp_zip is not None:
                    try:
                        tmp_zip.unlink(missing_ok=True)
                    except OSError:
                        pass
            return

        if path == "/__export.pdf":
            chrome_bin = (
                shutil.which("google-chrome")
                or shutil.which("chromium")
                or shutil.which("chromium-browser")
            )
            if not chrome_bin or not proj.target_file.is_file():
                self.send_json({"error": "Headless Chromium not found"}, status=501)
                return
            qs = urllib.parse.parse_qs(parsed.query)
            font_map = {
                "times": '"Times New Roman", Times, serif',
                "georgia": 'Georgia, "Times New Roman", serif',
                "garamond": '"EB Garamond", Garamond, Georgia, serif',
                "arial": "Arial, Helvetica, sans-serif",
                "helvetica": '"Helvetica Neue", Helvetica, Arial, sans-serif',
                "system": '"IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
            }
            override_rules = []
            page_rules = []
            raw_paper = (qs.get("paper") or [""])[0].lower()
            if raw_paper in ("letter", "a4"):
                page_rules.append(f"size: {raw_paper};")
            raw_margin = (qs.get("margin") or [""])[0]
            if raw_margin:
                try:
                    mv = max(0.2, min(2.5, float(raw_margin)))
                    page_rules.append(f"margin: {mv}in;")
                except ValueError:
                    pass
            raw_font = (qs.get("font") or [""])[0].lower()
            if raw_font in font_map:
                override_rules.append(f"font-family: {font_map[raw_font]} !important;")
            raw_size = (qs.get("size") or [""])[0]
            if raw_size:
                try:
                    sv = max(6.0, min(24.0, float(raw_size)))
                    override_rules.append(f"font-size: {sv}pt !important;")
                except ValueError:
                    pass
            raw_line = (qs.get("line") or [""])[0]
            if raw_line:
                try:
                    lv = max(0.8, min(3.0, float(raw_line)))
                    override_rules.append(f"line-height: {lv} !important;")
                except ValueError:
                    pass

            slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", proj.target_dir.name or "document").strip("-") or "document"
            tmp_pdf = None
            tmp_html = None
            try:
                source_uri = proj.target_file.resolve().as_uri()
                if page_rules or override_rules:
                    base_href = proj.target_file.resolve().parent.as_uri() + "/"
                    css_parts = []
                    if page_rules:
                        css_parts.append(f"@page {{ {' '.join(page_rules)} }}")
                    if override_rules:
                        joined = " ".join(override_rules)
                        css_parts.append(f"body, main.document {{ {joined} }}")
                    inject = f'<base href="{html.escape(base_href, quote=True)}"><style>' + " ".join(css_parts) + "</style>"
                    src_html = proj.target_file.read_text(encoding="utf-8", errors="replace")
                    if "</head>" in src_html:
                        src_html = src_html.replace("</head>", inject + "</head>", 1)
                    else:
                        src_html = inject + src_html
                    with tempfile.NamedTemporaryFile(suffix=".html", mode="w", encoding="utf-8", delete=False) as hf:
                        hf.write(src_html)
                        tmp_html = Path(hf.name)
                    source_uri = tmp_html.resolve().as_uri()

                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                    tmp_pdf = Path(tf.name)
                proc = subprocess.run(
                    [
                        chrome_bin,
                        "--headless=new",
                        "--disable-gpu",
                        "--no-pdf-header-footer",
                        f"--print-to-pdf={tmp_pdf}",
                        source_uri,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=30,
                )
                if proc.returncode != 0 or not tmp_pdf.exists() or tmp_pdf.stat().st_size == 0:
                    self.send_json({"error": "PDF export failed"}, status=500)
                    return
                pdf_bytes = tmp_pdf.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Disposition", f'attachment; filename="{slug}.pdf"')
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(pdf_bytes)))
                self.end_headers()
                self.wfile.write(pdf_bytes)
            except Exception as exc:
                self.send_json({"error": str(exc)}, status=500)
            finally:
                for tp in (tmp_pdf, tmp_html):
                    if tp is not None:
                        try:
                            tp.unlink(missing_ok=True)
                        except OSError:
                            pass
            return

        if path in ("/", "/index.html", f"/{proj.target_file.name}"):
            qs = urllib.parse.parse_qs(parsed.query)
            rev = qs.get("rev", [None])[0]
            data = proj.render_page(rev).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        rel = urllib.parse.unquote(path.lstrip("/"))
        if rel:
            base_resolved = proj.target_dir.resolve()
            candidate = (base_resolved / rel).resolve()
            if rel.startswith("materials/"):
                mat_resolved = (proj.target_dir / "materials").resolve()
                mat_exts = {".pdf", ".html", ".htm", ".txt", ".md"}
                if (
                    candidate.is_relative_to(mat_resolved)
                    and candidate.is_file()
                    and candidate.suffix.lower() in mat_exts
                ):
                    ctype = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
                    if candidate.suffix.lower() in (".md", ".txt"):
                        ctype = "text/plain; charset=utf-8"
                    elif candidate.suffix.lower() in (".html", ".htm"):
                        ctype = "text/html; charset=utf-8"
                    data = candidate.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    if candidate.suffix.lower() == ".pdf":
                        self.send_header("Content-Disposition", f'inline; filename="{candidate.name}"')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

            allowed_exts = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js"}
            if (
                candidate.is_relative_to(base_resolved)
                and candidate.is_file()
                and candidate.suffix.lower() in allowed_exts
            ):
                ctype = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
                data = candidate.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

        self.send_error(404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        proj, path = resolve_request_project(parsed.path)
        if proj is None:
            self.send_error(404)
            return
        proj.refresh_state()

        if path == "/__comments":
            try:
                body = self.read_json_body()
            except ValueError:
                self.send_json({"error": "invalid json"}, status=400)
                return
            content = (body.get("content") or "").strip()
            if not content:
                self.send_json({"error": "content required"}, status=400)
                return
            quote = (body.get("quote") or "").strip()
            anchor = (body.get("anchor") if body.get("anchor") is not None else quote).strip()
            new_comment = {
                "id": f"c-{uuid.uuid4().hex[:8]}",
                "author": (body.get("author") or DEFAULT_AUTHOR).strip(),
                "role": (body.get("role") or "user").strip(),
                "createdTime": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "quote": quote,
                "anchor": anchor,
                "note": (body.get("note") or "").strip(),
                "content": content,
                "resolved": False,
                "replies": [],
            }
            occ = body.get("occurrence")
            if isinstance(occ, int) and not isinstance(occ, bool) and occ >= 0:
                new_comment["occurrence"] = occ
            with LOCK:
                proj.state["comments"].append(new_comment)
                proj.save_comments_locked()
                comments = list(proj.state["comments"])
            self.send_json(comments, status=201)
            return

        m_reply = re.match(r"^/__comments/([^/]+)/reply$", path)
        if m_reply:
            cid = urllib.parse.unquote(m_reply.group(1))
            try:
                body = self.read_json_body()
            except ValueError:
                self.send_json({"error": "invalid json"}, status=400)
                return
            content = (body.get("content") or "").strip()
            if not content:
                self.send_json({"error": "content required"}, status=400)
                return
            with LOCK:
                target = next((c for c in proj.state["comments"] if c.get("id") == cid), None)
                if not target:
                    self.send_json({"error": "not found"}, status=404)
                    return
                target.setdefault("replies", []).append({
                    "id": f"r-{uuid.uuid4().hex[:8]}",
                    "author": (body.get("author") or DEFAULT_AUTHOR).strip(),
                    "createdTime": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "content": content,
                })
                proj.save_comments_locked()
                comments = list(proj.state["comments"])
            self.send_json(comments)
            return

        m_res = re.match(r"^/__comments/([^/]+)/resolve$", path)
        if m_res:
            cid = urllib.parse.unquote(m_res.group(1))
            with LOCK:
                target = next((c for c in proj.state["comments"] if c.get("id") == cid), None)
                if not target:
                    self.send_json({"error": "not found"}, status=404)
                    return
                target["resolved"] = not bool(target.get("resolved"))
                proj.save_comments_locked()
                comments = list(proj.state["comments"])
            self.send_json(comments)
            return

        self.send_error(404)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        proj, path = resolve_request_project(parsed.path)
        if proj is None:
            self.send_error(404)
            return
        proj.refresh_state()
        m_del = re.match(r"^/__comments/([^/]+)$", path)
        if m_del:
            cid = urllib.parse.unquote(m_del.group(1))
            with LOCK:
                before = len(proj.state["comments"])
                proj.state["comments"] = [c for c in proj.state["comments"] if c.get("id") != cid]
                if len(proj.state["comments"]) == before:
                    self.send_json({"error": "not found"}, status=404)
                    return
                proj.save_comments_locked()
                comments = list(proj.state["comments"])
            self.send_json(comments)
            return

        self.send_error(404)

    def log_message(self, format, *args):
        pass


class ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Live-reload HTML editor preview with diff history and comments.")
    parser.add_argument(
        "target",
        nargs="?",
        default=str(BASE_DIR / "example"),
        help="Directory containing index.html, path to an HTML file, or path to a projects.json manifest.",
    )
    parser.add_argument(
        "--projects",
        default=None,
        help="Path to a projects.json manifest listing projects to expose in the top project bar.",
    )
    parser.add_argument("--port", type=int, default=PORT, help="Port to bind (default: 8765 or $PORT).")
    parser.add_argument("--author", default=DEFAULT_AUTHOR, help="Default author name for new comments/replies.")
    args = parser.parse_args()

    PORT = args.port
    DEFAULT_AUTHOR = args.author

    config_candidate: Path | None = None
    if args.projects:
        config_candidate = Path(args.projects).expanduser().resolve()
    else:
        tp = Path(args.target).expanduser().resolve()
        if tp.is_file() and tp.suffix.lower() == ".json":
            config_candidate = tp
        elif tp.is_dir() and (tp / "projects.json").is_file() and not (tp / "index.html").is_file():
            config_candidate = (tp / "projects.json").resolve()

    if config_candidate is not None:
        MULTI_PROJECT_MODE = True
        PROJECTS_CONFIG_FILE = config_candidate
        load_projects_config(config_candidate, initial=True)
    else:
        MULTI_PROJECT_MODE = False
        TARGET_DIR, TARGET_FILE = resolve_target(args.target)
        COMMENTS_FILE = TARGET_DIR / "comments.json"
        single_ctx = ProjectContext(
            pid="default",
            title=TARGET_DIR.name or "Project",
            target_dir=TARGET_DIR,
            target_file=TARGET_FILE,
        )
        single_ctx.ensure_git_repo()
        with LOCK:
            single_ctx.load_git_history_locked()
            PROJECTS = [single_ctx]
            PROJECTS_BY_ID = {single_ctx.pid: single_ctx}
        single_ctx.refresh_state()

    threading.Thread(target=watcher, daemon=True).start()
    with ReusableTCPServer(("127.0.0.1", PORT), LiveHandler) as httpd:
        HTTPD = httpd
        if MULTI_PROJECT_MODE:
            names = ", ".join(p.title for p in PROJECTS)
            print(
                f"Serving {len(PROJECTS)} projects ({names}) from {PROJECTS_CONFIG_FILE} at http://127.0.0.1:{PORT}/",
                flush=True,
            )
        else:
            p0 = PROJECTS[0]
            print(
                f"Serving {p0.target_file} (+ {p0.comments_file.name}) with SSE + history + comments at http://127.0.0.1:{PORT}/",
                flush=True,
            )
        httpd.serve_forever()
    if RESTART_EVENT.is_set():
        os.execv(sys.executable, [sys.executable, *sys.argv])
