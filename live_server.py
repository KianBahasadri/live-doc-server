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
STATE = {
    "version": None,
    "html_mtime": None,
    "comments_mtime": None,
    "materials_sig": None,
    "git_head": None,
    # Each entry: {"id": str, "hash": str, "short": str, "is_root": bool, "time": str, "html": str, "diff_html": str, "summary": str}
    "history": [],
    "commit_cache": {},
    "comments": [],
}

UI_INJECT_TEMPLATE = r"""
<style id="__live_ui_css">
  :root {
    --__spring: cubic-bezier(0.34, 1.56, 0.64, 1);
    --__spring_snappy: cubic-bezier(0.22, 1.48, 0.36, 1);
    --__spring_soft: cubic-bezier(0.28, 1.32, 0.52, 1);
  }
  @keyframes __pop_in {
    0% { opacity: 0; transform: scale(0.84) translateY(5px); }
    100% { opacity: 1; transform: scale(1) translateY(0); }
  }
  @keyframes __slide_from_right {
    0% { opacity: 0; transform: translateX(44px); }
    100% { opacity: 1; transform: translateX(0); }
  }
  @keyframes __slide_from_left {
    0% { opacity: 0; transform: translateX(-44px); }
    100% { opacity: 1; transform: translateX(0); }
  }
  @keyframes __zoom_in_bounce {
    0% { transform: scale(0.96); }
    62% { transform: scale(1.018); }
    100% { transform: scale(1); }
  }
  @keyframes __zoom_out_bounce {
    0% { transform: scale(1.04); }
    62% { transform: scale(0.984); }
    100% { transform: scale(1); }
  }
  @keyframes __label_pop {
    0% { transform: scale(0.8); }
    60% { transform: scale(1.18); }
    100% { transform: scale(1); }
  }
  @keyframes __gap_spring {
    0% { opacity: 0; transform: scaleY(0.35); }
    100% { opacity: 1; transform: scaleY(1); }
  }
  html, body {
    overflow-x: hidden !important;
  }
  body {
    padding-top: 66px !important;
    padding-left: 234px !important;
    padding-right: 382px !important;
  }
  body.__ui_ready {
    transition: padding-left 0.42s var(--__spring_soft), padding-right 0.42s var(--__spring_soft);
  }
  body.__history_collapsed {
    padding-left: 12px !important;
  }
  body.__comments_collapsed {
    padding-right: 52px !important;
  }
  #__top_tabs {
    position: fixed;
    top: 0;
    left: 0;
    right: 0;
    height: 42px;
    background: #0f172a;
    border-bottom: 1px solid #374151;
    z-index: 10002;
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 0 14px;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    overflow-x: auto;
    user-select: none;
  }
  #__tab_indicator {
    position: absolute;
    top: 7px;
    height: 28px;
    left: 0;
    width: 0;
    background: #2563eb;
    border: 1px solid #3b82f6;
    border-radius: 6px;
    box-shadow: 0 2px 8px rgba(37, 99, 235, 0.35);
    pointer-events: none;
    z-index: 0;
  }
  body.__ui_ready #__tab_indicator {
    transition: left 0.38s var(--__spring), width 0.38s var(--__spring);
  }
  #__top_tabs button.top-tab {
    position: relative;
    z-index: 1;
    background: transparent;
    color: #9ca3af;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 5px 12px;
    font-size: 12.5px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
    transition: color 0.16s ease, background 0.16s ease, transform 0.2s var(--__spring_snappy);
  }
  #__top_tabs button.top-tab:hover {
    color: #f3f4f6;
  }
  #__top_tabs button.top-tab:active {
    transform: scale(0.94);
  }
  #__top_tabs button.top-tab.active {
    color: #ffffff;
    font-weight: 600;
  }
  #__material_viewer {
    position: fixed;
    top: 42px;
    left: 0;
    right: 0;
    bottom: 0;
    background: #1e293b;
    z-index: 10001;
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transform: translateX(36px);
    will-change: transform, opacity;
  }
  body.__ui_ready #__material_viewer {
    transition: transform 0.38s var(--__spring), opacity 0.24s ease, visibility 0s linear 0.38s;
  }
  body.__viewing_material #__material_viewer {
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
    transform: translateX(0);
    transition: transform 0.38s var(--__spring), opacity 0.24s ease, visibility 0s linear 0s;
  }
  #__material_viewer iframe.__mat_frame {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    border: 0;
    background: #fff;
    display: none;
    transition: filter 0.2s ease;
  }
  body.__mat_dark #__material_viewer iframe.__mat_frame:not(.__pdf_viewer_frame) {
    filter: invert(0.9) hue-rotate(180deg) brightness(0.95);
  }
  body.__mat_dark #__material_viewer iframe.__mat_frame.__pdf_viewer_frame {
    background: #0b1120;
  }
  #__mat_dark_btn {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    margin-left: auto;
    position: sticky;
    right: 0;
    z-index: 2;
    flex-shrink: 0;
    background: #1e293b;
    color: #cbd5e1;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
    transition: color 0.15s ease, background 0.15s ease, border-color 0.15s ease;
  }
  #__mat_dark_btn:hover {
    color: #f8fafc;
    background: #334155;
  }
  body.__mat_dark #__mat_dark_btn {
    background: #e2e8f0;
    color: #0f172a;
    border-color: #cbd5e1;
  }
  body.__mat_dark #__mat_dark_btn:hover {
    background: #f8fafc;
  }
  html.__mat_dark {
    color-scheme: dark;
  }
  body.__mat_dark {
    --bg: #0b1120;
    --paper: #141821;
    --text: #e5e7eb;
    --muted: #94a3b8;
    --border: #2d3748;
    background: #0b1120 !important;
    color: #e5e7eb !important;
  }
  body.__mat_dark main.document {
    background: #141821 !important;
    color: #e5e7eb !important;
    border-color: #2d3748 !important;
    box-shadow: 0 4px 24px rgba(0, 0, 0, 0.5) !important;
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
    color: #f1f5f9 !important;
  }
  body.__mat_dark main.document a {
    color: #60a5fa !important;
  }
  body.__mat_dark main.document code,
  body.__mat_dark main.document pre {
    background: #1e293b;
    color: #e2e8f0;
    border-radius: 3px;
  }
  body.__mat_dark main.document section {
    border-color: #2d3748 !important;
  }
  body.__mat_dark ins.__diff_add {
    background: rgba(34, 197, 94, 0.22);
    color: #bbf7d0;
  }
  body.__mat_dark del.__diff_del {
    background: rgba(239, 68, 68, 0.22);
    color: #fecaca;
  }
  body.__mat_dark mark.__comment_hl {
    background: rgba(250, 204, 21, 0.22);
    border-bottom-color: #facc15;
  }
  body.__mat_dark mark.__comment_hl.author-agent {
    background: rgba(96, 165, 250, 0.22);
    border-bottom-color: #60a5fa;
  }
  body.__mat_dark mark.__comment_hl.author-user {
    background: rgba(192, 132, 252, 0.22);
    border-bottom-color: #c084fc;
  }
  body.__mat_dark .__section_wc_badge {
    background: #1e293b;
    color: #cbd5e1;
    border-color: #334155;
  }
  body.__mat_dark .__section_wc_bracket {
    border-color: #475569;
  }
  #__material_viewer iframe.__mat_frame.active {
    display: block;
  }
  #__material_viewer iframe.__mat_frame.__slide_right {
    animation: __slide_from_right 0.36s var(--__spring) both;
  }
  #__material_viewer iframe.__mat_frame.__slide_left {
    animation: __slide_from_left 0.36s var(--__spring) both;
  }
  body.__viewing_material {
    overflow: hidden;
  }
  body.__viewing_material #__selection_comment_btn {
    display: none !important;
  }
  body.__ui_ready #__history_sidebar,
  body.__ui_ready #__comments_sidebar {
    transition: transform 0.42s var(--__spring);
  }
  body.__history_collapsed #__history_sidebar {
    transform: translateX(-102%);
    pointer-events: none;
  }
  body.__comments_collapsed #__comments_sidebar {
    transform: translateX(102%);
    pointer-events: none;
  }
  .__pane_toggle_btn {
    background: transparent;
    color: #9ca3af;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 2px 6px;
    font-size: 13px;
    line-height: 1;
    cursor: pointer;
    transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease, transform 0.2s var(--__spring_snappy);
  }
  .__pane_toggle_btn:hover {
    background: #1f2937;
    border-color: #374151;
    color: #f3f4f6;
  }
  .__pane_toggle_btn:active {
    transform: scale(0.88);
  }
  #__history_header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin: 0 0 10px;
    padding: 0 2px 0 6px;
  }
  #__history_header h3 {
    margin: 0;
    padding: 0;
  }
  #__comments_header_left {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  #__reopen_history_btn,
  #__reopen_comments_btn {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    position: fixed;
    z-index: 10001;
    background: #111827;
    color: #9ca3af;
    border: 1px solid #374151;
    border-radius: 8px;
    padding: 5px 10px;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 11.5px;
    font-weight: 500;
    cursor: pointer;
    box-shadow: 0 2px 10px rgba(0, 0, 0, 0.24);
    user-select: none;
    opacity: 0;
    pointer-events: none;
  }
  body.__ui_ready #__reopen_history_btn,
  body.__ui_ready #__reopen_comments_btn {
    transition: transform 0.36s var(--__spring), opacity 0.22s ease, background 0.16s ease, color 0.16s ease;
  }
  #__reopen_history_btn {
    top: 52px;
    left: 12px;
    transform: translateX(-22px) scale(0.82);
  }
  #__reopen_comments_btn {
    top: 162px;
    right: 14px;
    transform: translateX(22px) scale(0.82);
  }
  body.__history_collapsed #__reopen_history_btn {
    opacity: 1;
    pointer-events: auto;
    transform: translateX(0) scale(1);
  }
  body.__comments_collapsed #__reopen_comments_btn {
    opacity: 1;
    pointer-events: auto;
    transform: translateX(0) scale(1);
  }
  body.__history_collapsed #__reopen_history_btn:hover,
  body.__comments_collapsed #__reopen_comments_btn:hover {
    background: #1f2937;
    color: #f3f4f6;
  }
  body.__history_collapsed #__reopen_history_btn:active,
  body.__comments_collapsed #__reopen_comments_btn:active {
    transform: scale(0.93);
  }
  body.__comments_collapsed #__zoom_controls,
  body.__comments_collapsed #__page_breaks_controls,
  body.__comments_collapsed #__export_controls,
  body.__comments_collapsed #__wc_hud {
    right: 14px;
  }
  body.__comments_collapsed #__page_settings_panel {
    top: 162px;
    right: 14px;
  }
  #__history_sidebar {
    position: fixed;
    top: 42px;
    left: 0;
    bottom: 0;
    width: 230px;
    background: #111827;
    color: #e5e7eb;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 13px;
    padding: 14px 10px;
    overflow-y: auto;
    z-index: 9999;
    border-right: 1px solid #374151;
    user-select: none;
    transform: translateX(0);
    will-change: transform;
  }
  #__history_sidebar h3 {
    margin: 0 0 10px;
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: #9ca3af;
    padding: 0 6px;
  }
  #__history_sidebar a.hist-item {
    display: block;
    padding: 7px 9px;
    margin-bottom: 4px;
    border-radius: 6px;
    color: #e5e7eb;
    text-decoration: none;
    line-height: 1.35;
    transition: background 0.15s ease;
  }
  #__history_sidebar a.hist-item:hover {
    background: #1f2937;
  }
  #__history_sidebar a.hist-item.active {
    background: #2563eb;
    color: #ffffff;
  }
  #__history_sidebar .hist-meta {
    display: block;
    font-size: 11px;
    opacity: 0.75;
  }
  #__history_sidebar .hist-hash {
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 12.5px;
    letter-spacing: 0.02em;
  }
  #__diff_nav {
    display: none;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    margin: 0 2px 10px;
    padding: 5px 8px;
    background: #1f2937;
    border: 1px solid #374151;
    border-radius: 6px;
    font-size: 11.5px;
    color: #d1d5db;
  }
  #__diff_nav.visible {
    display: flex;
  }
  #__diff_nav button {
    background: #111827;
    color: #e5e7eb;
    border: 1px solid #374151;
    border-radius: 4px;
    padding: 2px 7px;
    font-size: 12px;
    cursor: pointer;
    line-height: 1.2;
    transition: background 0.15s ease, transform 0.18s var(--__spring_snappy);
  }
  #__diff_nav button:hover {
    background: #374151;
  }
  #__diff_nav button:active {
    transform: scale(0.9);
  }
  #__diff_nav_label {
    font-variant-numeric: tabular-nums;
    font-weight: 500;
    color: #9ca3af;
  }
  ins.__diff_add {
    background: rgba(34, 197, 94, 0.24);
    color: inherit;
    text-decoration: none;
    border-radius: 2px;
  }
  del.__diff_del {
    background: rgba(239, 68, 68, 0.24);
    color: inherit;
    text-decoration: line-through;
    border-radius: 2px;
  }
  ins.__diff_add.__diff_focus,
  del.__diff_del.__diff_focus {
    box-shadow: 0 0 0 2px #3b82f6;
  }

  /* Inline comment highlights */
  mark.__comment_hl {
    background: rgba(251, 191, 36, 0.28);
    border-bottom: 2px solid #d97706;
    color: inherit;
    border-radius: 2px;
    cursor: pointer;
    padding: 0 1px;
    transition: background 0.18s ease, box-shadow 0.18s ease;
  }
  mark.__comment_hl:hover,
  mark.__comment_hl.active {
    background: rgba(251, 191, 36, 0.58);
    box-shadow: 0 0 0 2px rgba(217, 119, 6, 0.35);
  }
  mark.__comment_hl.resolved {
    background: rgba(156, 163, 175, 0.18);
    border-bottom: 1px dashed #9ca3af;
  }
  mark.__comment_hl.author-agent {
    background: rgba(167, 139, 250, 0.24);
    border-bottom-color: #7c3aed;
  }
  mark.__comment_hl.author-agent:hover,
  mark.__comment_hl.author-agent.active {
    background: rgba(167, 139, 250, 0.48);
  }
  mark.__comment_hl.author-user {
    background: rgba(96, 165, 250, 0.24);
    border-bottom-color: #2563eb;
  }
  mark.__comment_hl.author-user:hover,
  mark.__comment_hl.author-user.active {
    background: rgba(96, 165, 250, 0.48);
  }

  /* Right Comments Sidebar */
  #__comments_sidebar {
    position: fixed;
    top: 42px;
    right: 0;
    bottom: 0;
    width: 340px;
    background: transparent;
    color: #111827;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 13px;
    z-index: 9999;
    display: flex;
    flex-direction: column;
    padding-bottom: 58px;
    transform: translateX(0);
    will-change: transform;
  }
  #__comments_header {
    padding: 14px 14px 10px;
    border-bottom: 1px solid #d1d5db;
    flex-shrink: 0;
  }
  #__comments_header_top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 8px;
  }
  #__comments_header h3 {
    margin: 0;
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: #4b5563;
  }
  #__comments_count {
    background: #e5e7eb;
    color: #1f2937;
    font-size: 11px;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 999px;
  }
  #__comments_filters {
    display: flex;
    gap: 4px;
    margin-bottom: 4px;
  }
  #__comments_filters button {
    flex: 1;
    background: #ffffff;
    color: #4b5563;
    border: 1px solid #d1d5db;
    border-radius: 5px;
    padding: 4px 6px;
    font-size: 11px;
    cursor: pointer;
    transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease, transform 0.2s var(--__spring_snappy);
  }
  #__comments_filters button:active {
    transform: scale(0.94);
  }
  #__comments_filters button.active {
    background: #2563eb;
    border-color: #2563eb;
    color: #fff;
    font-weight: 600;
  }
  #__comments_list {
    flex: 1;
    overflow-y: auto;
    padding: 10px 12px 24px;
  }
  .c-card {
    background: #1f2937;
    color: #f3f4f6;
    border: 1px solid #374151;
    border-radius: 7px;
    padding: 10px 11px;
    margin-bottom: 10px;
    cursor: pointer;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.14);
    transition: border-color 0.15s ease, background 0.15s ease, box-shadow 0.15s ease;
  }
  .c-card:hover {
    background: #263143;
  }
  .c-card.active {
    border-color: #fbbf24;
    background: #293548;
    box-shadow: 0 0 0 1px #fbbf24;
  }
  .c-card.resolved {
    opacity: 0.6;
  }
  .c-meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    margin-bottom: 5px;
  }
  .c-author {
    font-weight: 600;
    font-size: 12px;
    color: #f9fafb;
  }
  .c-quote {
    font-family: Georgia, "Times New Roman", serif;
    font-size: 11.5px;
    font-style: italic;
    color: #9ca3af;
    margin: 4px 0 7px;
    display: -webkit-box;
    -webkit-line-clamp: 3;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .c-note {
    font-size: 10.5px;
    color: #f59e0b;
    margin: -3px 0 6px;
  }
  .c-body {
    font-size: 12.5px;
    line-height: 1.45;
    color: #f3f4f6;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .c-replies {
    margin-top: 8px;
    padding-top: 7px;
    border-top: 1px solid #374151;
  }
  .c-reply {
    font-size: 12px;
    margin-bottom: 6px;
    padding-left: 7px;
    border-left: 2px solid #4b5563;
  }
  .c-reply-author {
    font-weight: 600;
    color: #d1d5db;
    font-size: 11px;
  }
  .c-actions {
    display: flex;
    gap: 6px;
    margin-top: 8px;
  }
  .c-actions button {
    background: #111827;
    color: #d1d5db;
    border: 1px solid #374151;
    border-radius: 4px;
    padding: 3px 7px;
    font-size: 11px;
    cursor: pointer;
  }
  .c-actions button:hover {
    background: #374151;
    color: #fff;
  }
  .c-reply-form,
  #__new_comment_box {
    margin-top: 8px;
    background: #111827;
    border: 1px solid #4b5563;
    border-radius: 6px;
    padding: 8px;
  }
  .c-reply-form textarea,
  #__new_comment_box textarea,
  #__new_comment_box input {
    width: 100%;
    background: #1f2937;
    color: #f9fafb;
    border: 1px solid #374151;
    border-radius: 4px;
    padding: 6px 7px;
    font-family: inherit;
    font-size: 12px;
    margin-bottom: 6px;
    resize: vertical;
  }
  .c-form-btns {
    display: flex;
    gap: 6px;
    justify-content: flex-end;
  }
  .c-form-btns button {
    padding: 4px 9px;
    border-radius: 4px;
    font-size: 11.5px;
    cursor: pointer;
    border: 1px solid #374151;
    background: #1f2937;
    color: #e5e7eb;
  }
  .c-form-btns button.primary {
    background: #2563eb;
    border-color: #2563eb;
    color: #fff;
    font-weight: 600;
  }

  /* Floating "+ Comment" button on text selection */
  #__selection_comment_btn {
    position: fixed;
    display: none;
    z-index: 10001;
    background: #111827;
    color: #fbbf24;
    border: 1px solid #d97706;
    border-radius: 999px;
    padding: 5px 12px;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.3);
    animation: __pop_in 0.28s var(--__spring) both;
    transition: background 0.15s ease, transform 0.22s var(--__spring_snappy);
  }
  #__selection_comment_btn:hover {
    background: #1f2937;
  }
  #__selection_comment_btn:active {
    transform: scale(0.93);
  }

  /* Zoom controls on the left edge of Comments sidebar */
  #__zoom_controls {
    position: fixed;
    top: 54px;
    right: 350px;
    z-index: 10001;
    display: flex;
    align-items: center;
    gap: 2px;
    background: #111827;
    border: 1px solid #374151;
    border-radius: 8px;
    padding: 3px;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    box-shadow: 0 2px 10px rgba(0, 0, 0, 0.28);
    user-select: none;
  }
  body.__ui_ready #__zoom_controls {
    transition: right 0.42s var(--__spring);
  }
  #__zoom_controls button {
    background: transparent;
    color: #e5e7eb;
    border: none;
    border-radius: 5px;
    padding: 4px 8px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    line-height: 1;
    transition: background 0.15s ease, color 0.15s ease, transform 0.2s var(--__spring_snappy);
  }
  #__zoom_controls button:hover {
    background: #1f2937;
    color: #ffffff;
  }
  #__zoom_controls button:active {
    transform: scale(0.86);
  }
  #__zoom_controls #__zoom_label {
    min-width: 44px;
    text-align: center;
    font-variant-numeric: tabular-nums;
    color: #9ca3af;
    font-weight: 500;
  }
  #__zoom_controls #__zoom_label.__label_pop {
    animation: __label_pop 0.28s var(--__spring) both;
  }

  /* Page breaks pill + gear icon directly below zoom controls */
  #__page_breaks_controls {
    position: fixed;
    top: 90px;
    right: 350px;
    z-index: 10002;
    background: #111827;
    color: #9ca3af;
    border: 1px solid #374151;
    border-radius: 8px;
    padding: 0;
    display: flex;
    flex-direction: row;
    align-items: center;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    box-shadow: 0 2px 10px rgba(0, 0, 0, 0.24);
    user-select: none;
    overflow: hidden;
  }
  body.__ui_ready #__page_breaks_controls {
    transition: right 0.42s var(--__spring), background 0.16s ease, border-color 0.16s ease;
  }
  body.__show_page_breaks #__page_breaks_controls {
    background: #2563eb;
    border-color: #3b82f6;
  }
  #__page_breaks_btn {
    background: transparent;
    color: #9ca3af;
    border: none;
    padding: 5px 10px;
    font-family: inherit;
    font-size: 11.5px;
    font-weight: 500;
    cursor: pointer;
    line-height: 1.2;
    transition: background 0.16s ease, color 0.16s ease, transform 0.2s var(--__spring_snappy);
  }
  #__page_breaks_btn:hover {
    background: #1f2937;
    color: #f3f4f6;
  }
  #__page_breaks_btn:active {
    transform: scale(0.94);
  }
  #__page_breaks_btn.active {
    color: #ffffff;
    font-weight: 600;
  }
  #__page_breaks_btn.active:hover {
    background: #1d4ed8;
  }
  .__page_breaks_pipe {
    display: none;
    width: 1px;
    height: 16px;
    background: rgba(255, 255, 255, 0.3);
    flex-shrink: 0;
  }
  body.__show_page_breaks .__page_breaks_pipe {
    display: block;
  }
  #__page_settings_btn {
    display: none;
    align-items: center;
    justify-content: center;
    background: transparent;
    color: #e0e7ff;
    border: none;
    padding: 5px 7px;
    cursor: pointer;
    line-height: 1;
    transition: background 0.16s ease, color 0.16s ease, transform 0.2s var(--__spring_snappy);
  }
  body.__show_page_breaks #__page_settings_btn {
    display: inline-flex;
  }
  #__page_settings_btn:hover,
  #__page_settings_btn.open {
    background: #1d4ed8;
    color: #ffffff;
  }
  #__page_settings_btn:active {
    transform: scale(0.9);
  }
  #__page_settings_panel {
    display: none;
    position: fixed;
    top: 128px;
    right: 52px;
    z-index: 10003;
    width: 238px;
    background: #111827;
    color: #e5e7eb;
    border: 1px solid #374151;
    border-radius: 10px;
    padding: 12px 13px;
    box-shadow: 0 10px 28px rgba(0, 0, 0, 0.42);
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 12px;
    user-select: none;
  }
  body.__ui_ready #__page_settings_panel {
    transition: right 0.42s var(--__spring);
  }
  body.__show_page_breaks #__page_settings_panel.open {
    display: block;
  }
  #__page_settings_panel .__ps_header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 10px;
    padding-bottom: 6px;
    border-bottom: 1px solid #1f2937;
  }
  #__page_settings_panel .__ps_title {
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: #9ca3af;
  }
  #__page_settings_panel .__ps_reset {
    background: transparent;
    border: 1px solid #374151;
    color: #cbd5e1;
    border-radius: 5px;
    padding: 2px 7px;
    font-size: 10.5px;
    font-weight: 500;
    cursor: pointer;
  }
  #__page_settings_panel .__ps_reset:hover {
    background: #1f2937;
    color: #ffffff;
  }
  #__page_settings_panel .__ps_row {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin-bottom: 9px;
  }
  #__page_settings_panel .__ps_row:last-child {
    margin-bottom: 0;
  }
  #__page_settings_panel .__ps_label {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 11px;
    color: #cbd5e1;
  }
  #__page_settings_panel .__ps_val {
    font-variant-numeric: tabular-nums;
    color: #93c5fd;
    font-weight: 600;
  }
  #__page_settings_panel select {
    width: 100%;
    background: #1f2937;
    color: #f3f4f6;
    border: 1px solid #374151;
    border-radius: 5px;
    padding: 4px 6px;
    font-size: 11.5px;
    font-family: inherit;
  }
  #__page_settings_panel input[type="range"] {
    width: 100%;
    accent-color: #3b82f6;
    cursor: pointer;
    margin: 0;
  }
  #__export_controls {
    position: fixed;
    top: 126px;
    right: 350px;
    z-index: 10001;
    background: #111827;
    color: #9ca3af;
    border: 1px solid #374151;
    border-radius: 8px;
    padding: 3px 4px 3px 9px;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    box-shadow: 0 2px 10px rgba(0, 0, 0, 0.24);
    user-select: none;
    display: flex;
    flex-direction: row;
    align-items: center;
    gap: 5px;
  }
  body.__ui_ready #__export_controls {
    transition: right 0.42s var(--__spring);
  }
  #__export_controls .__export_label {
    font-size: 11px;
    font-weight: 500;
    color: #9ca3af;
    line-height: 1;
    pointer-events: none;
  }
  #__export_controls .__export_row {
    display: flex;
    align-items: center;
    gap: 0;
  }
  #__export_controls button {
    background: transparent;
    color: #e5e7eb;
    border: none;
    border-radius: 5px;
    padding: 4px 6px;
    font-size: 11.5px;
    font-weight: 600;
    cursor: pointer;
    line-height: 1;
    transition: background 0.15s ease, color 0.15s ease, transform 0.2s var(--__spring_snappy);
  }
  #__export_controls button:hover {
    background: #1f2937;
    color: #ffffff;
  }
  #__export_controls button:active {
    transform: scale(0.9);
  }
  #__export_controls button:disabled {
    opacity: 0.6;
    cursor: wait;
  }
  #__export_controls .__export_pipe {
    color: #4b5563;
    font-size: 11px;
    line-height: 1;
    pointer-events: none;
    padding: 0 1px;
  }
  main.document {
    position: relative;
    transform-origin: top center;
  }
  main.document.__anim_work_left {
    animation: __slide_from_left 0.36s var(--__spring) both;
  }
  main.document.__anim_zoom_in {
    animation: __zoom_in_bounce 0.32s var(--__spring) both;
  }
  main.document.__anim_zoom_out {
    animation: __zoom_out_bounce 0.32s var(--__spring) both;
  }
  @media screen {
    body:not(.__show_page_breaks) > main.document {
      padding-left: 2.25rem !important;
      padding-right: 2.25rem !important;
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", "Inter", Roboto, sans-serif !important;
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
    box-shadow: 0 1px 12px rgba(0, 0, 0, 0.10) !important;
  }
  .__page_gap {
    position: relative;
    z-index: 2;
    list-style: none !important;
    height: 24px;
    background: #f3f4f6;
    border-top: 1px solid #d1d5db;
    border-bottom: 1px solid #d1d5db;
    box-shadow: inset 0 6px 8px -6px rgba(0, 0, 0, 0.12);
    display: flex;
    align-items: center;
    justify-content: flex-end;
    padding-right: 16px;
    pointer-events: none;
    user-select: none;
    animation: __gap_spring 0.3s var(--__spring) both;
  }
  .__page_gap::marker {
    content: "";
  }
  .__page_gap span {
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    color: #9ca3af;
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
    gap: 28px;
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
    color: #111827;
    box-shadow: 0 3px 16px rgba(15, 23, 42, 0.14);
    border: 1px solid #d1d5db;
    flex-shrink: 0;
    overflow: hidden;
  }
  body.__mat_dark .__page_sheet {
    background: #141821;
    color: #e5e7eb;
    border-color: #2d3748;
    box-shadow: 0 6px 24px rgba(0, 0, 0, 0.55);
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
    zoom: 1 !important;
  }
  .__page_footer_num {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 18px;
    text-align: center;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 10px;
    font-weight: 500;
    letter-spacing: 0.04em;
    color: #9ca3af;
    pointer-events: none;
    user-select: none;
  }
  body.__mat_dark .__page_footer_num {
    color: #64748b;
  }
  @media print {
    #__paged_view {
      display: none !important;
    }
    body.__paged_active > main.document {
      position: static !important;
      left: auto !important;
      visibility: visible !important;
      pointer-events: auto !important;
    }
  }

  /* Bottom-right selection & section word count HUD */
  #__wc_hud {
    position: fixed;
    bottom: 16px;
    right: 16px;
    z-index: 10003;
    background: #111827;
    color: #e5e7eb;
    border: 1px solid #374151;
    border-radius: 8px;
    padding: 6px 11px;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    box-shadow: 0 2px 10px rgba(0, 0, 0, 0.28);
    user-select: none;
    transition: border-color 0.15s ease, color 0.15s ease;
  }
  body.__ui_ready #__wc_hud {
    transition: right 0.42s var(--__spring), border-color 0.18s ease, color 0.18s ease;
  }
  #__wc_hud.has-selection {
    border-color: #3b82f6;
    color: #f9fafb;
  }
  #__wc_hud .wc-over {
    color: #fca5a5;
    font-weight: 700;
  }
  #__wc_hud .wc-ok,
  #__wc_hud .wc-under {
    color: #d1d5db;
    font-weight: 500;
  }

  /* Per-section low-contrast bracket + neutral n / x chip outside the page */
  [data-word-max],
  [data-word-limit] {
    position: relative;
  }
  .__section_wc_bracket {
    position: absolute;
    width: 18px;
    border-top: 1.5px solid rgba(100, 116, 139, 0.35);
    border-right: 1.5px solid rgba(100, 116, 139, 0.35);
    border-bottom: 1.5px solid rgba(100, 116, 139, 0.35);
    border-radius: 0 5px 5px 0;
    pointer-events: none;
    z-index: 5;
  }
  .__section_wc_bracket.over {
    border-color: rgba(220, 38, 38, 0.7);
  }
  .__section_wc_badge {
    position: absolute;
    top: 50%;
    left: 100%;
    transform: translate(-50%, -50%);
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 10.5px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    line-height: 1.15;
    text-align: center;
    padding: 3px 5px;
    border-radius: 6px;
    border: 1px solid #d1d5db;
    background: #ffffff;
    color: #6b7280;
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
    background: #fef2f2;
    border-color: #dc2626;
    color: #991b1b;
    font-weight: 600;
  }

  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
      animation-duration: 0.01ms !important;
      transition-duration: 0.01ms !important;
    }
  }
  @media print {
    html, html.__mat_dark {
      color-scheme: light !important;
    }
    body, body.__mat_dark {
      --bg: #ffffff;
      --paper: #ffffff;
      --text: #111827;
      --muted: #4b5563;
      --border: #d1d5db;
      background: #ffffff !important;
      color: #111827 !important;
      padding-top: 0 !important;
      padding-left: 0 !important;
      padding-right: 0 !important;
    }
    main.document, body.__mat_dark main.document {
      background: #ffffff !important;
      color: #111827 !important;
      box-shadow: none !important;
      border: none !important;
      zoom: 1 !important;
    }
    body.__mat_dark main.document h1,
    body.__mat_dark main.document h2,
    body.__mat_dark main.document h3,
    body.__mat_dark main.document h4,
    body.__mat_dark main.document strong {
      color: #111827 !important;
    }
    body.__mat_dark main.document code,
    body.__mat_dark main.document pre {
      background: transparent !important;
      color: inherit !important;
    }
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
    .__page_gap,
    .__page_break_line,
    .__section_wc_bracket,
    .__section_wc_badge {
      display: none !important;
    }
    body.__viewing_material main {
      display: block !important;
    }
    ins.__diff_add { background: transparent !important; }
    del.__diff_del { display: none !important; }
    mark.__comment_hl {
      background: transparent !important;
      border-bottom: none !important;
      box-shadow: none !important;
      padding: 0 !important;
    }
  }
</style>

<nav id="__top_tabs">
  <div id="__tab_indicator"></div>
  <button type="button" class="top-tab active" data-tab="work">My Work</button>
  __TOP_TAB_BUTTONS__
  <button type="button" id="__mat_dark_btn" title="Toggle dark theme" aria-pressed="false">&#9680; Dark</button>
</nav>

<div id="__material_viewer"></div>

<aside id="__history_sidebar">
  <div id="__history_header">
    <h3>Edit History</h3>
    <button type="button" id="__toggle_history_btn" class="__pane_toggle_btn" title="Hide Edit History" aria-label="Hide Edit History">&laquo;</button>
  </div>
  <div id="__diff_nav">
    <button type="button" id="__diff_prev" title="Previous edit in this revision">&lsaquo;</button>
    <span id="__diff_nav_label">1 / 1</span>
    <button type="button" id="__diff_next" title="Next edit in this revision">&rsaquo;</button>
  </div>
  __SIDEBAR_ITEMS__
</aside>

<button type="button" id="__reopen_history_btn" title="Show Edit History">&raquo; History</button>

<aside id="__comments_sidebar">
  <div id="__comments_header">
    <div id="__comments_header_top">
      <div id="__comments_header_left">
        <button type="button" id="__toggle_comments_btn" class="__pane_toggle_btn" title="Hide Comments" aria-label="Hide Comments">&raquo;</button>
        <h3>Comments</h3>
      </div>
      <span id="__comments_count">0</span>
    </div>
    <div id="__comments_filters">
      <button type="button" data-filter="open" class="active">Open</button>
      <button type="button" data-filter="resolved">Resolved</button>
      <button type="button" data-filter="all">All</button>
    </div>
    <div id="__new_comment_box" style="display:none;">
      <div id="__new_comment_quote" class="c-quote" style="display:none;"></div>
      <input type="text" id="__new_comment_author" placeholder="Author" value="__DEFAULT_AUTHOR__">
      <textarea id="__new_comment_text" rows="3" placeholder="Write a comment..."></textarea>
      <div class="c-form-btns">
        <button type="button" id="__new_comment_cancel">Cancel</button>
        <button type="button" id="__new_comment_submit" class="primary">Post</button>
      </div>
    </div>
  </div>
  <div id="__comments_list"></div>
</aside>

<button type="button" id="__selection_comment_btn">+ Comment</button>

<div id="__zoom_controls" title="Document zoom">
  <button type="button" data-zoom="out" aria-label="Zoom out">−</button>
  <button type="button" data-zoom="reset" id="__zoom_label" title="Reset zoom">100%</button>
  <button type="button" data-zoom="in" aria-label="Zoom in">+</button>
</div>

<div id="__page_breaks_controls" role="group" aria-label="Page preview controls">
  <button type="button" id="__page_breaks_btn" title="Toggle print-accurate page preview">Pages: Off</button>
  <span class="__page_breaks_pipe" aria-hidden="true"></span>
  <button type="button" id="__page_settings_btn" title="Page layout settings" aria-label="Page layout settings" aria-expanded="false" aria-controls="__page_settings_panel">
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="3"></circle>
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"></path>
    </svg>
  </button>
</div>
<div id="__page_settings_panel" role="dialog" aria-label="Page layout settings">
  <div class="__ps_header">
    <span class="__ps_title">Page Layout</span>
    <button type="button" class="__ps_reset" id="__ps_reset_btn">Reset</button>
  </div>
  <div class="__ps_row">
    <label class="__ps_label" for="__ps_paper"><span>Paper</span></label>
    <select id="__ps_paper">
      <option value="letter">US Letter (8.5 &times; 11 in)</option>
      <option value="a4">A4 (210 &times; 297 mm)</option>
    </select>
  </div>
  <div class="__ps_row">
    <label class="__ps_label" for="__ps_font"><span>Font</span></label>
    <select id="__ps_font">
      <option value="default">Document default</option>
      <option value="times">Times New Roman</option>
      <option value="georgia">Georgia</option>
      <option value="garamond">EB Garamond / Garamond</option>
      <option value="arial">Arial</option>
      <option value="helvetica">Helvetica</option>
      <option value="system">System Sans</option>
    </select>
  </div>
  <div class="__ps_row">
    <label class="__ps_label" for="__ps_size"><span>Font size</span><span class="__ps_val" id="__ps_size_val">Default</span></label>
    <input type="range" id="__ps_size" min="8.5" max="15" step="0.5" value="12">
  </div>
  <div class="__ps_row">
    <label class="__ps_label" for="__ps_line"><span>Line height</span><span class="__ps_val" id="__ps_line_val">Default</span></label>
    <input type="range" id="__ps_line" min="1.0" max="2.2" step="0.05" value="1.6">
  </div>
  <div class="__ps_row">
    <label class="__ps_label" for="__ps_margin"><span>Margins</span><span class="__ps_val" id="__ps_margin_val">1.00 in</span></label>
    <input type="range" id="__ps_margin" min="0.4" max="1.5" step="0.05" value="1.0">
  </div>
</div>
<div id="__export_controls" role="group" aria-label="Export options">
  <span class="__export_label">Export</span>
  <div class="__export_row">
    <button type="button" id="__export_pdf_btn" title="Export clean PDF">PDF</button>
    <span class="__export_pipe" aria-hidden="true">|</span>
    <button type="button" id="__export_git_btn" title="Export Git repository history (.zip)">Git</button>
  </div>
</div>
<button type="button" id="__reopen_comments_btn" title="Show Comments">&laquo; Comments</button>

<div id="__wc_hud"></div>

<script id="__live_ui_js">
(function () {
  const SCROLL_KEY = "live_reload_scroll_y";
  const FILTER_KEY = "live_comments_filter";
  const params = new URLSearchParams(location.search);
  const saved = sessionStorage.getItem(SCROLL_KEY);
  const restoredScrollY = saved !== null ? (parseInt(saved, 10) || 0) : null;
  if (saved !== null) {
    sessionStorage.removeItem(SCROLL_KEY);
  }

  const PAGE_VERSION = "__PAGE_VERSION__";
  const es = new EventSource("/__events");
  es.onmessage = (ev) => {
    if (ev.data && ev.data !== PAGE_VERSION) {
      sessionStorage.setItem(SCROLL_KEY, String(window.scrollY));
      location.reload();
    }
  };

  const DEFAULT_AUTHOR = __DEFAULT_AUTHOR_JSON__;
  let COMMENTS = __COMMENTS_JSON__;
  let currentFilter = sessionStorage.getItem(FILTER_KEY) || "open";
  let pendingQuote = "";

  function authorClass(c) {
    const r = (c.role || "").toLowerCase();
    const a = (c.author || "").toLowerCase();
    if (r === "agent" || a.includes("antigravity") || a.includes("assistant")) return "author-agent";
    if (r === "user" || a === DEFAULT_AUTHOR.toLowerCase()) return "author-user";
    return "author-peer";
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatTime(iso) {
    if (!iso) return "";
    try {
      const d = new Date(iso);
      return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", hour12: true });
    } catch {
      return iso;
    }
  }

  // Normalize text for flexible quote anchoring across whitespace/smart-quotes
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

    // Collect text nodes inside main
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

    let idx = normDoc.indexOf(normQuery);
    if (idx === -1) {
      idx = normDoc.toLowerCase().indexOf(normQuery.toLowerCase());
    }
    if (idx === -1) return false;

    const rawStart = map[idx];
    const rawEnd = (idx + normQuery.length < map.length) ? map[idx + normQuery.length] : full.length;

    // Wrap overlapping slices of text nodes (iterate in reverse so offsets stay valid)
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
    const marks = document.querySelectorAll(`mark.__comment_hl[data-comment-id="${CSS.escape(id)}"]`);
    if (card) {
      card.classList.add("active");
      if (scrollCard) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
    if (marks.length) {
      marks.forEach((m) => m.classList.add("active"));
      if (scrollDoc) marks[0].scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  function renderComments() {
    clearHighlights();
    const listEl = document.getElementById("__comments_list");
    const countEl = document.getElementById("__comments_count");
    const openCount = COMMENTS.filter((c) => !c.resolved).length;
    countEl.textContent = `${openCount} open / ${COMMENTS.length}`;

    document.querySelectorAll("#__comments_filters button").forEach((b) => {
      b.classList.toggle("active", b.dataset.filter === currentFilter);
    });

    const visible = COMMENTS.filter((c) => {
      if (currentFilter === "open") return !c.resolved;
      if (currentFilter === "resolved") return !!c.resolved;
      return true;
    });

    for (const c of visible) {
      highlightQuoteInMain(c);
    }

    if (!visible.length) {
      listEl.innerHTML = `<div style="color:#6b7280;text-align:center;padding:24px 8px;">No ${currentFilter} comments.</div>`;
      return;
    }

    listEl.innerHTML = visible.map((c) => {
      const aCls = authorClass(c);
      const rCls = c.resolved ? "resolved" : "";
      const quoteHtml = c.quote ? `<div class="c-quote">“${escapeHtml(c.quote)}”</div>` : "";
      const noteHtml = c.note ? `<div class="c-note">${escapeHtml(c.note)}</div>` : "";
      const repliesHtml = (c.replies && c.replies.length)
        ? `<div class="c-replies">${c.replies.map((r) => `
            <div class="c-reply">
              <div class="c-reply-author">${escapeHtml(r.author)}</div>
              <div class="c-body">${escapeHtml(r.content)}</div>
            </div>`).join("")}</div>`
        : "";
      return `
        <div class="c-card ${aCls} ${rCls}" data-comment-id="${escapeHtml(c.id)}">
          <div class="c-meta">
            <span class="c-author">${escapeHtml(c.author)}</span>
          </div>
          ${quoteHtml}
          ${noteHtml}
          <div class="c-body">${escapeHtml(c.content)}</div>
          ${repliesHtml}
          <div class="c-actions">
            <button type="button" data-action="reply" data-id="${escapeHtml(c.id)}">Reply</button>
            <button type="button" data-action="resolve" data-id="${escapeHtml(c.id)}">${c.resolved ? "Reopen" : "Resolve"}</button>
            <button type="button" data-action="delete" data-id="${escapeHtml(c.id)}">Delete</button>
          </div>
          <div class="c-reply-form" data-reply-box="${escapeHtml(c.id)}" style="display:none;">
            <textarea rows="2" placeholder="Write a reply..."></textarea>
            <div class="c-form-btns">
              <button type="button" data-action="cancel-reply" data-id="${escapeHtml(c.id)}">Cancel</button>
              <button type="button" class="primary" data-action="send-reply" data-id="${escapeHtml(c.id)}">Reply</button>
            </div>
          </div>
        </div>`;
    }).join("");
  }

  // Click on inline highlight -> activate comment card
  document.addEventListener("click", (e) => {
    const mark = e.target.closest("mark.__comment_hl");
    if (mark) {
      e.stopPropagation();
      setActiveComment(mark.dataset.commentId, false, true);
      return;
    }
  });

  // Clicks inside comments sidebar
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
          box.style.display = box.style.display === "none" ? "block" : "none";
          box.querySelector("textarea").focus();
        }
      } else if (act === "cancel-reply") {
        const box = document.querySelector(`.c-reply-form[data-reply-box="${CSS.escape(id)}"]`);
        if (box) box.style.display = "none";
      } else if (act === "send-reply") {
        const box = document.querySelector(`.c-reply-form[data-reply-box="${CSS.escape(id)}"]`);
        const text = box.querySelector("textarea").value.trim();
        if (!text) return;
        const resp = await fetch(`/__comments/${encodeURIComponent(id)}/reply`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ author: DEFAULT_AUTHOR, content: text }),
        });
        if (resp.ok) {
          COMMENTS = await resp.json();
          renderComments();
        }
      } else if (act === "resolve") {
        const resp = await fetch(`/__comments/${encodeURIComponent(id)}/resolve`, { method: "POST" });
        if (resp.ok) {
          COMMENTS = await resp.json();
          renderComments();
        }
      } else if (act === "delete") {
        if (!confirm("Delete this comment?")) return;
        const resp = await fetch(`/__comments/${encodeURIComponent(id)}`, { method: "DELETE" });
        if (resp.ok) {
          COMMENTS = await resp.json();
          renderComments();
        }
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
  const selBtn = document.getElementById("__selection_comment_btn");

  function openNewComment(quote) {
    pendingQuote = (quote || "").trim();
    if (pendingQuote) {
      newQuoteEl.textContent = `“${pendingQuote}”`;
      newQuoteEl.style.display = "block";
    } else {
      newQuoteEl.style.display = "none";
    }
    newBox.style.display = "block";
    newTextEl.value = "";
    newTextEl.focus();
    selBtn.style.display = "none";
  }

  document.getElementById("__new_comment_cancel").addEventListener("click", () => {
    newBox.style.display = "none";
    pendingQuote = "";
  });
  document.getElementById("__new_comment_submit").addEventListener("click", async () => {
    const content = newTextEl.value.trim();
    if (!content || !pendingQuote) return;
    const author = newAuthorEl.value.trim() || DEFAULT_AUTHOR;
    const resp = await fetch("/__comments", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        author,
        role: author.toLowerCase() === DEFAULT_AUTHOR.toLowerCase() ? "user" : "reviewer",
        quote: pendingQuote,
        anchor: pendingQuote,
        content,
      }),
    });
    if (resp.ok) {
      COMMENTS = await resp.json();
      newBox.style.display = "none";
      pendingQuote = "";
      if (currentFilter === "resolved") currentFilter = "open";
      renderComments();
    }
  });

  // Floating "+ Comment" button on selecting text in <main>
  document.addEventListener("mouseup", (e) => {
    if (e.target.closest("#__comments_sidebar") || e.target.closest("#__history_sidebar") || e.target === selBtn) {
      return;
    }
    const sel = window.getSelection();
    const text = sel ? sel.toString().trim() : "";
    const main = document.querySelector("main") || document.body;
    if (text.length >= 2 && sel.rangeCount > 0 && main.contains(sel.getRangeAt(0).commonAncestorContainer)) {
      const rect = sel.getRangeAt(0).getBoundingClientRect();
      const minLeft = document.body.classList.contains("__history_collapsed") ? 20 : 250;
      const maxRight = document.body.classList.contains("__comments_collapsed") ? window.innerWidth - 130 : window.innerWidth - 460;
      selBtn.style.left = Math.min(maxRight, Math.max(minLeft, rect.right - 20)) + "px";
      selBtn.style.top = Math.max(10, rect.top - 36) + "px";
      selBtn.style.display = "block";
      selBtn.dataset.quote = text;
    } else {
      selBtn.style.display = "none";
    }
  });

  selBtn.addEventListener("mousedown", (e) => e.preventDefault());
  selBtn.addEventListener("click", () => {
    if (document.body.classList.contains("__comments_collapsed")) {
      setCommentsCollapsed(false);
    }
    openNewComment(selBtn.dataset.quote || "");
  });

  const MATERIALS = __MATERIALS_JSON__;
  const TAB_KEY = "live_active_tab";
  const topTabsEl = document.getElementById("__top_tabs");
  const tabIndicatorEl = document.getElementById("__tab_indicator");
  const materialViewerEl = document.getElementById("__material_viewer");
  const materialFrames = {};
  let currentTabIdx = 0;

  function updateTabIndicator() {
    const activeBtn = topTabsEl.querySelector("button.top-tab.active");
    if (!activeBtn || !tabIndicatorEl) return;
    tabIndicatorEl.style.left = activeBtn.offsetLeft + "px";
    tabIndicatorEl.style.width = activeBtn.offsetWidth + "px";
  }

  function triggerAnim(el, cls) {
    if (!el) return;
    el.classList.remove(cls);
    void el.offsetWidth;
    el.classList.add(cls);
    el.addEventListener("animationend", () => el.classList.remove(cls), { once: true });
  }

  function switchTab(tabId, animate) {
    const tabButtons = Array.from(topTabsEl.querySelectorAll("button.top-tab"));
    const mat = MATERIALS.find((m) => m.id === tabId);
    const activeId = mat ? mat.id : "work";
    const nextIdx = Math.max(0, tabButtons.findIndex((b) => b.dataset.tab === activeId));
    const dir = nextIdx >= currentTabIdx ? 1 : -1;
    const wasMaterial = document.body.classList.contains("__viewing_material");
    currentTabIdx = nextIdx;

    sessionStorage.setItem(TAB_KEY, activeId);
    tabButtons.forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === activeId);
    });
    updateTabIndicator();

    if (mat) {
      let frame = materialFrames[mat.id];
      if (!frame) {
        const isPdf = /\.pdf(?:$|[?#])/i.test(mat.url || "");
        frame = document.createElement("iframe");
        frame.className = isPdf ? "__mat_frame __pdf_viewer_frame" : "__mat_frame";
        frame.src = isPdf ? "/__pdf_viewer?src=" + encodeURIComponent(mat.url) : mat.url;
        materialViewerEl.appendChild(frame);
        materialFrames[mat.id] = frame;
      }
      Object.values(materialFrames).forEach((f) => {
        f.classList.remove("active", "__slide_right", "__slide_left");
      });
      frame.classList.add("active");
      document.body.classList.add("__viewing_material");
      if (animate && wasMaterial) {
        triggerAnim(frame, dir > 0 ? "__slide_right" : "__slide_left");
      }
    } else {
      document.body.classList.remove("__viewing_material");
      if (animate && wasMaterial) {
        triggerAnim(docMainEl, "__anim_work_left");
      }
    }
  }

  topTabsEl.addEventListener("click", (e) => {
    const btn = e.target.closest("button.top-tab");
    if (btn) switchTab(btn.dataset.tab, true);
  });

  const MAT_DARK_KEY = "live_mat_dark";
  const matDarkBtn = document.getElementById("__mat_dark_btn");
  function applyMatDark(on, skipRelayout) {
    document.documentElement.classList.toggle("__mat_dark", !!on);
    document.body.classList.toggle("__mat_dark", !!on);
    if (matDarkBtn) {
      matDarkBtn.setAttribute("aria-pressed", on ? "true" : "false");
      matDarkBtn.innerHTML = on ? "&#9728; Light" : "&#9680; Dark";
      matDarkBtn.title = on ? "Switch to light theme" : "Switch to dark theme";
    }
    Object.values(materialFrames).forEach((f) => {
      try {
        f.contentWindow && f.contentWindow.postMessage({ type: "live-mat-dark", dark: !!on }, window.location.origin);
      } catch (e) {}
    });
    if (!skipRelayout && typeof renderPageBreaks === "function") renderPageBreaks();
  }
  applyMatDark(localStorage.getItem(MAT_DARK_KEY) === "1", true);
  if (matDarkBtn) {
    matDarkBtn.addEventListener("click", () => {
      const next = !document.body.classList.contains("__mat_dark");
      localStorage.setItem(MAT_DARK_KEY, next ? "1" : "0");
      applyMatDark(next);
    });
  }

  const ZOOM_KEY = "live_doc_zoom";
  const zoomControlsEl = document.getElementById("__zoom_controls");
  const zoomLabelEl = document.getElementById("__zoom_label");
  const docMainEl = document.querySelector("main") || document.body;
  let currentZoom = parseInt(sessionStorage.getItem(ZOOM_KEY) || "100", 10);
  if (Number.isNaN(currentZoom) || currentZoom < 60 || currentZoom > 160) currentZoom = 100;

  switchTab(sessionStorage.getItem(TAB_KEY) || "work", false);

  function computePagedZoom() {
    const leftEdge = document.body.classList.contains("__history_collapsed") ? 0 : 230;
    const rightEdge = document.body.classList.contains("__comments_collapsed") ? 0 : 340;
    let paperW = 816;
    if (typeof PAPER_SIZES !== "undefined" && typeof printPrefs !== "undefined" && PAPER_SIZES[printPrefs.paper]) {
      paperW = PAPER_SIZES[printPrefs.paper].w;
    }
    const needed = paperW + 46;
    const avail = Math.max(240, window.innerWidth - leftEdge - rightEdge - 8);
    const fit = avail < needed ? Math.max(0.45, avail / needed) : 1;
    return Math.min(currentZoom / 100, fit);
  }

  function applyZoom(pct, animate) {
    const prevZoom = currentZoom;
    currentZoom = Math.min(160, Math.max(60, pct));
    sessionStorage.setItem(ZOOM_KEY, String(currentZoom));
    const isPaged = document.body.classList.contains("__show_page_breaks");
    docMainEl.style.zoom = (isPaged || currentZoom === 100) ? "" : (currentZoom / 100).toFixed(2);
    const pv = document.getElementById("__paged_view");
    if (pv) {
      const pz = computePagedZoom();
      pv.style.zoom = Math.abs(pz - 1) < 0.002 ? "" : pz.toFixed(3);
    }
    zoomLabelEl.textContent = currentZoom + "%";
    if (animate && currentZoom !== prevZoom) {
      docMainEl.classList.remove("__anim_zoom_in", "__anim_zoom_out");
      triggerAnim(docMainEl, currentZoom > prevZoom ? "__anim_zoom_in" : "__anim_zoom_out");
      triggerAnim(zoomLabelEl, "__label_pop");
      setTimeout(() => {
        renderSectionWordLimits();
        renderPageBreaks();
      }, 340);
    }
  }

  zoomControlsEl.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-zoom]");
    if (!btn) return;
    const action = btn.dataset.zoom;
    if (action === "in") applyZoom(currentZoom + 10, true);
    else if (action === "out") applyZoom(currentZoom - 10, true);
    else if (action === "reset") applyZoom(100, true);
  });

  applyZoom(currentZoom, false);

  renderComments();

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
    return clone.innerText || clone.textContent || "";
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
      const rangeText = info.min > 0 ? `${info.min}–${info.max}` : `max ${info.max}`;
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

  const PAGE_BREAKS_KEY = "live_page_breaks";
  const PRINT_PREFS_KEY = "live_print_prefs";
  const FONT_STACKS = {
    times: '"Times New Roman", Times, serif',
    georgia: 'Georgia, "Times New Roman", serif',
    garamond: '"EB Garamond", Garamond, Georgia, serif',
    arial: 'Arial, Helvetica, sans-serif',
    helvetica: '"Helvetica Neue", Helvetica, Arial, sans-serif',
    system: 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
  };
  const PAPER_SIZES = {
    letter: { w: 816, h: 1056 },
    a4: { w: 794, h: 1123 },
  };
  const DEFAULT_PRINT_PREFS = {
    paper: "letter",
    font: "default",
    size: null,
    line: null,
    margin: 1.0,
  };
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

  let showPageBreaks = sessionStorage.getItem(PAGE_BREAKS_KEY) === "on";

  function syncPrintPanelUI() {
    if (!psPaper) return;
    psPaper.value = printPrefs.paper;
    psFont.value = printPrefs.font;
    psSize.value = String(printPrefs.size !== null ? printPrefs.size : 12);
    psSizeVal.textContent = printPrefs.size !== null ? `${printPrefs.size} pt` : "Default";
    psLine.value = String(printPrefs.line !== null ? printPrefs.line : 1.6);
    psLineVal.textContent = printPrefs.line !== null ? printPrefs.line.toFixed(2) : "Default";
    psMargin.value = String(printPrefs.margin);
    psMarginVal.textContent = `${printPrefs.margin.toFixed(2)} in`;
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
  p, li {
    orphans: 2;
    widows: 2;
  }
  body, main.document {
    ${bodyOverrides}
  }
  main.document {
    padding: 0 !important;
    width: auto !important;
    min-width: 0 !important;
    max-width: none !important;
  }
}
`;
  }

  function setSettingsOpen(open) {
    if (!pageSettingsPanel || !pageSettingsBtn) return;
    const active = !!open && showPageBreaks;
    pageSettingsPanel.classList.toggle("open", active);
    pageSettingsBtn.classList.toggle("open", active);
    pageSettingsBtn.setAttribute("aria-expanded", active ? "true" : "false");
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
    pageBreaksBtn.textContent = showPageBreaks ? "Pages: On" : "Pages: Off";
    applyPrintStyles();
    if (!showPageBreaks) {
      document.body.classList.remove("__paged_active");
      docMainEl.style.zoom = currentZoom === 100 ? "" : (currentZoom / 100).toFixed(2);
      setSettingsOpen(false);
      void docMainEl.offsetHeight;
      renderSectionWordLimits();
      requestAnimationFrame(() => {
        if (!showPageBreaks) renderSectionWordLimits();
      });
      if (typeof updateSelectionWordCount === "function") updateSelectionWordCount();
      return;
    }

    // Measure exact unzoomed print layout on docMainEl (hidden off-flow once sheets render)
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
          const st = getComputedStyle(p);
          if (st.display === "none") return NodeFilter.FILTER_REJECT;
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

    // Collect breakable flow blocks in document order
    const blocks = [];
    function collectBlocks(container) {
      for (const ch of Array.from(container.children)) {
        if (
          ch.classList.contains("__section_wc_bracket") ||
          ch.classList.contains("__section_wc_badge") ||
          ch.classList.contains("__page_gap") ||
          ch.classList.contains("__page_break_line")
        ) {
          continue;
        }
        if (ch.matches("hr.page-break")) {
          blocks.push(ch);
          continue;
        }
        const st = getComputedStyle(ch);
        if (st.display === "none") continue;
        const keepTogether = st.breakInside === "avoid" || st.pageBreakInside === "avoid";
        if (
          !keepTogether &&
          (ch.tagName === "SECTION" ||
            ch.tagName === "ARTICLE" ||
            ch.tagName === "UL" ||
            ch.tagName === "OL" ||
            ch.classList.contains("cast-grid"))
        ) {
          collectBlocks(ch);
        } else {
          blocks.push(ch);
        }
      }
    }
    collectBlocks(docMainEl);

    // Compute exact slice boundaries [startY, endY] relative to contentTop
    const slices = [];
    let sliceStartY = 0;
    let pageStartY = null;
    let lastBottomY = null;
    let pageBlocks = [];

    for (const blk of blocks) {
      if (blk.matches("hr.page-break")) {
        if (pageBlocks.length > 0) {
          slices.push({ startY: sliceStartY, endY: Math.max(sliceStartY + 1, lastBottomY) });
          pageStartY = null;
          lastBottomY = null;
          pageBlocks = [];
          sliceStartY = null;
        }
        continue;
      }

      const r = rectOf(blk);
      if (pageStartY === null) {
        pageStartY = r.top;
        if (sliceStartY === null) sliceStartY = r.top;
        lastBottomY = r.bottom;
        pageBlocks = [blk];
        continue;
      }

      if (r.bottom - pageStartY <= PAGE_CONTENT_H) {
        lastBottomY = Math.max(lastBottomY, r.bottom);
        pageBlocks.push(blk);
        continue;
      }

      const st = getComputedStyle(blk);
      const keepTogether =
        /^H[1-6]$/.test(blk.tagName) ||
        st.breakInside === "avoid" ||
        st.pageBreakInside === "avoid";
      const splittableTag =
        blk.tagName === "P" || blk.tagName === "LI" || blk.tagName === "BLOCKQUOTE";
      const lines = !keepTogether && splittableTag ? getLineBoxes(blk) : [];

      if (lines.length >= 4) {
        let lineIdx = 0;
        let didSplit = false;
        while (lineIdx < lines.length) {
          let overflowIdx = -1;
          for (let i = lineIdx; i < lines.length; i++) {
            if (lines[i].bottom - pageStartY > PAGE_CONTENT_H) {
              overflowIdx = i;
              break;
            }
          }
          if (overflowIdx === -1) break;

          let splitAt = overflowIdx;
          const remaining = lines.length - splitAt;
          if (splitAt - lineIdx >= 2 && remaining === 1 && splitAt - lineIdx > 2) {
            splitAt -= 1;
          }
          if (splitAt - lineIdx < 2) {
            if (!didSplit) break;
            splitAt = overflowIdx;
          }
          if (splitAt === 0 && !didSplit) break;

          const breakY = (lines[splitAt - 1].bottom + lines[splitAt].top) / 2 + 0.5;
          slices.push({ startY: sliceStartY, endY: breakY });
          sliceStartY = breakY;
          pageStartY = lines[splitAt].top;
          lineIdx = splitAt;
          didSplit = true;
        }
        if (didSplit) {
          lastBottomY = lines[lines.length - 1].bottom;
          pageBlocks = [blk];
          continue;
        }
      }

      const pulled = [];
      while (pageBlocks.length > 1 && pulled.length < 3 && isKeepWithNext(pageBlocks[pageBlocks.length - 1])) {
        pulled.unshift(pageBlocks.pop());
      }
      const breakTarget = pulled.length ? pulled[0] : blk;
      const prevEndEl = pageBlocks[pageBlocks.length - 1];
      const breakY = (rectOf(prevEndEl).bottom + rectOf(breakTarget).top) / 2;
      slices.push({ startY: sliceStartY, endY: breakY });
      sliceStartY = breakY;
      pageStartY = rectOf(breakTarget).top;
      lastBottomY = r.bottom;
      pageBlocks = [...pulled, blk];
    }

    if (sliceStartY !== null && totalContentH > sliceStartY) {
      slices.push({ startY: sliceStartY, endY: totalContentH });
    }
    if (!slices.length) {
      slices.push({ startY: 0, endY: totalContentH });
    }

    // Build real separated paper sheets matching exact print size & margins
    const baseClone = docMainEl.cloneNode(true);
    baseClone.removeAttribute("id");
    baseClone.querySelectorAll(".__section_wc_bracket, .__section_wc_badge, .__page_gap, .__page_break_line, hr.page-break").forEach((n) => n.remove());

    const pz = computePagedZoom();
    pagedViewEl.style.zoom = Math.abs(pz - 1) < 0.002 ? "" : pz.toFixed(3);
    const sheetEls = [];
    slices.forEach((sl, idx) => {
      const sheet = document.createElement("div");
      sheet.className = "__page_sheet";
      sheet.style.width = `${paper.w}px`;
      sheet.style.height = `${paper.h}px`;
      sheet.style.padding = `${padTop}px ${padRight}px ${padBottom}px ${padLeft}px`;

      const vp = document.createElement("div");
      vp.className = "__page_viewport";
      vp.style.height = `${Math.min(PAGE_CONTENT_H + 8, Math.max(1, sl.endY - sl.startY))}px`;

      const clone = baseClone.cloneNode(true);
      clone.className = (clone.className ? clone.className + " " : "") + "__page_clone";
      clone.style.transform = `translateY(-${sl.startY}px)`;
      clone.style.padding = "0";
      clone.style.margin = "0";
      clone.style.width = "100%";
      clone.style.minWidth = "0";
      clone.style.maxWidth = "none";

      const footer = document.createElement("div");
      footer.className = "__page_footer_num";
      footer.textContent = `Page ${idx + 1} / ${slices.length}`;

      vp.appendChild(clone);
      sheet.appendChild(vp);
      sheet.appendChild(footer);
      pagedViewEl.appendChild(sheet);
      sheetEls.push(sheet);
    });

    // Render vertical section word-count brackets cleanly outside the page sheets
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
      const rangeText = info.min > 0 ? `${info.min}–${info.max}` : `max ${info.max}`;
      badge.title = `${info.label}: ${info.n} words (limit: ${rangeText})`;

      bracket.appendChild(badge);
      pagedViewEl.appendChild(bracket);
    });

    if (typeof updateSelectionWordCount === "function") updateSelectionWordCount();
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
    const onPrefChange = () => {
      savePrintPrefs();
      syncPrintPanelUI();
      renderPageBreaks();
    };
    psPaper.addEventListener("change", () => { printPrefs.paper = psPaper.value; onPrefChange(); });
    psFont.addEventListener("change", () => { printPrefs.font = psFont.value; onPrefChange(); });
    psSize.addEventListener("input", () => { printPrefs.size = parseFloat(psSize.value); onPrefChange(); });
    psLine.addEventListener("input", () => { printPrefs.line = parseFloat(psLine.value); onPrefChange(); });
    psMargin.addEventListener("input", () => { printPrefs.margin = parseFloat(psMargin.value); onPrefChange(); });
    psResetBtn.addEventListener("click", () => {
      printPrefs = { ...DEFAULT_PRINT_PREFS };
      onPrefChange();
    });
  }

  async function runDownloadExport(btn, urlPath, fallbackName, onError) {
    const origText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "…";
    try {
      const res = await fetch(urlPath, { cache: "no-store" });
      if (!res.ok) {
        if (onError) onError();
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
      btn.textContent = "✓";
      setTimeout(() => { btn.textContent = origText; }, 1100);
    } catch {
      if (onError) onError();
    } finally {
      btn.disabled = false;
      if (btn.textContent === "…") btn.textContent = origText;
    }
  }

  const exportPdfBtn = document.getElementById("__export_pdf_btn");
  if (exportPdfBtn) {
    exportPdfBtn.addEventListener("click", () => {
      let pdfUrl = "/__export.pdf";
      if (showPageBreaks) {
        const qp = new URLSearchParams();
        qp.set("paper", printPrefs.paper);
        qp.set("margin", String(printPrefs.margin));
        if (printPrefs.font !== "default") qp.set("font", printPrefs.font);
        if (printPrefs.size !== null) qp.set("size", String(printPrefs.size));
        if (printPrefs.line !== null) qp.set("line", String(printPrefs.line));
        pdfUrl += "?" + qp.toString();
      }
      runDownloadExport(exportPdfBtn, pdfUrl, "document.pdf", () => window.print());
    });
  }

  const exportGitBtn = document.getElementById("__export_git_btn");
  if (exportGitBtn) {
    exportGitBtn.addEventListener("click", () => {
      runDownloadExport(exportGitBtn, "/__export.git.zip", "document-git.zip", () => {
        const orig = exportGitBtn.textContent;
        exportGitBtn.textContent = "N/A";
        setTimeout(() => { exportGitBtn.textContent = orig; }, 1200);
      });
    });
  }

  const HIST_COLLAPSED_KEY = "live_history_collapsed";
  const COMM_COLLAPSED_KEY = "live_comments_collapsed";
  const toggleHistBtn = document.getElementById("__toggle_history_btn");
  const reopenHistBtn = document.getElementById("__reopen_history_btn");
  const toggleCommBtn = document.getElementById("__toggle_comments_btn");
  const reopenCommBtn = document.getElementById("__reopen_comments_btn");

  let paneRelayoutTimer = null;
  function schedulePaneRelayout() {
    if (paneRelayoutTimer) clearTimeout(paneRelayoutTimer);
    paneRelayoutTimer = setTimeout(() => {
      renderSectionWordLimits();
      renderPageBreaks();
    }, 440);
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
  setCommentsCollapsed(sessionStorage.getItem(COMM_COLLAPSED_KEY) === "1", true);

  document.addEventListener("selectionchange", updateSelectionWordCount);
  document.addEventListener("mouseup", updateSelectionWordCount);
  window.addEventListener("resize", () => {
    updateTabIndicator();
    renderSectionWordLimits();
    renderPageBreaks();
  });

  updateTabIndicator();
  renderSectionWordLimits();
  renderPageBreaks();
  updateSelectionWordCount();

  // Group diff highlights into jumpable hunks after zoom & page breaks settle
  const diffNavEl = document.getElementById("__diff_nav");
  const diffNavLabelEl = document.getElementById("__diff_nav_label");
  const diffPrevBtn = document.getElementById("__diff_prev");
  const diffNextBtn = document.getElementById("__diff_next");
  const diffHunks = [];
  Array.from(docMainEl.querySelectorAll("ins.__diff_add, del.__diff_del")).forEach((el) => {
    const prev = diffHunks[diffHunks.length - 1];
    if (prev && prev.parentElement === el.parentElement && Math.abs(el.getBoundingClientRect().top - prev.getBoundingClientRect().top) < 28) {
      return;
    }
    diffHunks.push(el);
  });
  let activeDiffIdx = 0;

  function jumpToDiff(idx, smooth) {
    if (!diffHunks.length) return;
    activeDiffIdx = ((idx % diffHunks.length) + diffHunks.length) % diffHunks.length;
    const target = diffHunks[activeDiffIdx];
    docMainEl.querySelectorAll(".__diff_focus").forEach((n) => n.classList.remove("__diff_focus"));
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

  document.querySelectorAll("#__history_sidebar a.hist-item").forEach((link) => {
    link.addEventListener("click", () => {
      const href = link.getAttribute("href") || "";
      if (href.includes("rev=clean") || link.dataset.isRoot === "1") {
        sessionStorage.setItem(SCROLL_KEY, String(window.scrollY));
      } else {
        sessionStorage.setItem(JUMP_DIFF_KEY, "1");
      }
    });
  });

  const isDiffView = params.get("rev") !== "clean" && diffHunks.length > 0;
  if (isDiffView && diffNavEl) {
    diffNavEl.classList.add("visible");
    diffNavLabelEl.textContent = `1 / ${diffHunks.length}`;
    diffPrevBtn.addEventListener("click", () => jumpToDiff(activeDiffIdx - 1, true));
    diffNextBtn.addEventListener("click", () => jumpToDiff(activeDiffIdx + 1, true));
  }

  const activeHistItem = document.querySelector("#__history_sidebar a.hist-item.active");
  if (activeHistItem && isDiffView) {
    activeHistItem.addEventListener("click", (e) => {
      e.preventDefault();
      sessionStorage.removeItem(JUMP_DIFF_KEY);
      jumpToDiff(activeDiffIdx + 1, true);
    });
  }

  requestAnimationFrame(() => {
    if (restoredScrollY !== null) {
      window.scrollTo(0, restoredScrollY);
    } else if (shouldJumpToDiff && diffHunks.length) {
      jumpToDiff(0, true);
    }
    requestAnimationFrame(() => document.body.classList.add("__ui_ready"));
  });
})();
</script>
"""


def tokenize_html(fragment: str):
    return re.findall(r"<[^>]+>|[A-Za-z0-9'’\-]+|\s+|[^\sA-Za-z0-9<]+", fragment)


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


def materials_signature():
    mat_dir = TARGET_DIR / "materials"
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


def make_version_locked():
    return f"{BOOT_ID}-{STATE['html_mtime']}-{STATE['comments_mtime']}-{STATE['materials_sig']}-{STATE['git_head']}"


def run_git(*git_args, check=False):
    return subprocess.run(
        ["git", "-C", str(TARGET_DIR), *git_args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=check,
    )


def ensure_git_repo():
    global GIT_ENABLED
    if not shutil.which("git"):
        GIT_ENABLED = False
        return
    if (TARGET_DIR / ".git").exists():
        GIT_ENABLED = True
        return
    # Avoid creating a nested .git inside the live-doc-server repository itself (e.g., ./example)
    try:
        if TARGET_DIR.resolve().is_relative_to(BASE_DIR.resolve()):
            GIT_ENABLED = False
            return
    except Exception:
        pass
    TARGET_DIR.mkdir(parents=True, exist_ok=True)
    res = run_git("init")
    GIT_ENABLED = (res.returncode == 0)


def format_commit_time(unix_ts: int) -> str:
    dt = datetime.fromtimestamp(unix_ts)
    t_str = dt.strftime("%I:%M %p").lstrip("0")
    if dt.date() == datetime.now().date():
        return t_str
    return f"{dt.strftime('%b %d')}, {t_str}"


def git_head_hash() -> str:
    if not GIT_ENABLED:
        return ""
    res = run_git("rev-parse", "HEAD")
    return res.stdout.strip() if res.returncode == 0 else ""


def commit_target_locked(summary: str) -> bool:
    if not GIT_ENABLED or not TARGET_FILE.exists():
        return False
    fname = TARGET_FILE.name
    run_git("add", "--", fname)
    st = run_git("status", "--porcelain", "--", fname)
    if not st.stdout.strip():
        return False
    cfg_args = []
    if run_git("config", "user.name").returncode != 0:
        cfg_args.extend(["-c", f"user.name={DEFAULT_AUTHOR}"])
    if run_git("config", "user.email").returncode != 0:
        cfg_args.extend(["-c", "user.email=live-doc-server@localhost"])
    msg = (summary or "Updated").replace("\n", " ").strip()
    res = run_git(*cfg_args, "commit", "-m", msg, "--", fname)
    return res.returncode == 0


def load_git_history_locked():
    if not GIT_ENABLED:
        return
    fname = TARGET_FILE.name
    res = run_git("log", "--reverse", "--format=%H%x1f%h%x1f%at%x1f%s", "--", fname)
    if res.returncode != 0:
        STATE["history"] = []
        STATE["git_head"] = ""
        return
    cache = STATE["commit_cache"]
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
            show = run_git("show", f"{full_hash}:{fname}")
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
    STATE["history"] = loaded
    STATE["git_head"] = loaded[-1]["hash"] if loaded else ""


def save_comments_locked():
    COMMENTS_FILE.write_text(
        json.dumps(STATE["comments"], indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    STATE["comments_mtime"] = COMMENTS_FILE.stat().st_mtime_ns
    STATE["version"] = make_version_locked()
    COND.notify_all()


def refresh_state():
    html_mtime = TARGET_FILE.stat().st_mtime_ns if TARGET_FILE.exists() else 0
    comments_mtime = COMMENTS_FILE.stat().st_mtime_ns if COMMENTS_FILE.exists() else 0
    mat_sig = materials_signature()
    cur_head = git_head_hash() if GIT_ENABLED else ""

    with LOCK:
        changed = False
        if GIT_ENABLED and cur_head != (STATE["git_head"] or ""):
            load_git_history_locked()
            changed = True

        if html_mtime and STATE["html_mtime"] != html_mtime:
            new_html = TARGET_FILE.read_text(encoding="utf-8")
            hist = STATE["history"]
            if GIT_ENABLED:
                if not hist:
                    if commit_target_locked("Initial snapshot"):
                        load_git_history_locked()
                        changed = True
                elif new_html != hist[-1]["html"]:
                    _, summary = build_diff_html(hist[-1]["html"], new_html)
                    if commit_target_locked(summary):
                        load_git_history_locked()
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
            STATE["html_mtime"] = html_mtime

        if STATE["comments_mtime"] != comments_mtime:
            if COMMENTS_FILE.exists():
                try:
                    STATE["comments"] = json.loads(COMMENTS_FILE.read_text(encoding="utf-8"))
                except Exception:
                    pass
            else:
                STATE["comments"] = []
            if STATE["comments_mtime"] is not None:
                changed = True
            STATE["comments_mtime"] = comments_mtime

        if STATE["materials_sig"] != mat_sig:
            if STATE["materials_sig"] is not None:
                changed = True
            STATE["materials_sig"] = mat_sig

        new_ver = make_version_locked()
        if STATE["version"] != new_ver:
            STATE["version"] = new_ver
            if changed:
                COND.notify_all()
        return changed


def watcher():
    warned_mtime = None
    while not RESTART_EVENT.is_set():
        try:
            refresh_state()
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
                        print(f"Code change detected in {SCRIPT_PATH.name} — restarting...", flush=True)
                        RESTART_EVENT.set()
                        with LOCK:
                            COND.notify_all()
                        if HTTPD is not None:
                            HTTPD.shutdown()
                        return
        except Exception:
            pass
        time.sleep(0.15)


def load_materials():
    mat_dir = TARGET_DIR / "materials"
    if not mat_dir.is_dir():
        return []
    mat_resolved = mat_dir.resolve()
    allowed = {".pdf", ".html", ".htm", ".md", ".txt"}
    tabs_file = mat_dir / "tabs.json"
    entries = []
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
                        entries.append({
                            "id": tid,
                            "title": title,
                            "file": fname,
                            "url": f"/materials/{urllib.parse.quote(fname)}",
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
                entries.append({
                    "id": tid,
                    "title": title,
                    "file": cand.name,
                    "url": f"/materials/{urllib.parse.quote(cand.name)}",
                    "kind": "pdf" if cand.suffix.lower() == ".pdf" else "html",
                })
    return entries


def render_page(rev_param: str):
    with LOCK:
        hist = list(STATE["history"])
        comments = list(STATE["comments"])
        version = STATE["version"] or "0-0"
    if not hist:
        return "<html><body><p>Target HTML file not found.</p></body></html>"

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
    clean_cls = "hist-item active" if active_key == "clean" else "hist-item"
    items.append(
        f'<a class="{clean_cls}" href="/?rev=clean"><strong>Clean View</strong>'
        f'<span class="hist-meta">No diff highlights</span></a>'
    )
    for h in reversed(hist):
        cls = "hist-item active" if active_key == h["id"] else "hist-item"
        label = html.escape(h["short"])
        href = "/" if h["id"] == latest_id else f"/?rev={urllib.parse.quote(h['id'])}"
        root_attr = ' data-is-root="1"' if h.get("is_root") else ""
        items.append(
            f'<a class="{cls}" href="{href}"{root_attr}><strong class="hist-hash">{label}</strong>'
            f'<span class="hist-meta">{html.escape(h["time"])} — {html.escape(h["summary"])}</span></a>'
        )

    materials = load_materials()
    tab_buttons = [
        f'<button type="button" class="top-tab" data-tab="{html.escape(m["id"], quote=True)}">{html.escape(m["title"])}</button>'
        for m in materials
    ]
    materials_json = json.dumps(materials, ensure_ascii=False).replace("</", "<\\/")
    comments_json = json.dumps(comments, ensure_ascii=False).replace("</", "<\\/")
    injected = (
        UI_INJECT_TEMPLATE
        .replace("__TOP_TAB_BUTTONS__", "\n  ".join(tab_buttons))
        .replace("__MATERIALS_JSON__", materials_json)
        .replace("__SIDEBAR_ITEMS__", "\n  ".join(items))
        .replace("__PAGE_VERSION__", version)
        .replace("__COMMENTS_JSON__", comments_json)
        .replace("__DEFAULT_AUTHOR__", html.escape(DEFAULT_AUTHOR, quote=True))
        .replace("__DEFAULT_AUTHOR_JSON__", json.dumps(DEFAULT_AUTHOR, ensure_ascii=False))
    )
    if "</body>" in html_out:
        return html_out.replace("</body>", injected + "</body>", 1)
    return html_out + injected


PDF_VIEWER_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__PDF_TITLE__</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf_viewer.min.css">
<style>
  :root {
    color-scheme: light;
    --bg: #e2e8f0;
    --bar-bg: #f8fafc;
    --bar-border: #cbd5e1;
    --fg: #0f172a;
    --muted: #475569;
    --btn-bg: #ffffff;
    --btn-border: #cbd5e1;
    --btn-hover: #f1f5f9;
    --page-shadow: 0 2px 10px rgba(15, 23, 42, 0.16);
    --sel-bg: rgba(37, 99, 235, 0.25);
    --accent: #2563eb;
  }
  html.dark,
  body.dark {
    color-scheme: dark;
    --bg: #0b1120;
    --bar-bg: #0f172a;
    --bar-border: #1e293b;
    --fg: #e2e8f0;
    --muted: #94a3b8;
    --btn-bg: #1e293b;
    --btn-border: #334155;
    --btn-hover: #334155;
    --page-shadow: 0 4px 18px rgba(0, 0, 0, 0.55);
    --sel-bg: rgba(96, 165, 250, 0.36);
    --accent: #60a5fa;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    background: var(--bg);
    color: var(--fg);
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    overflow: hidden;
  }
  #toolbar {
    height: 38px;
    background: var(--bar-bg);
    border-bottom: 1px solid var(--bar-border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 0 12px;
    font-size: 12.5px;
    user-select: none;
    position: relative;
    z-index: 10;
  }
  .tb-group {
    display: flex;
    align-items: center;
    gap: 4px;
  }
  .tb-btn, .tb-link {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    height: 26px;
    min-width: 26px;
    padding: 0 8px;
    background: var(--btn-bg);
    color: var(--fg);
    border: 1px solid var(--btn-border);
    border-radius: 5px;
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    text-decoration: none;
    transition: background 0.12s ease, border-color 0.12s ease;
  }
  .tb-btn:hover, .tb-link:hover {
    background: var(--btn-hover);
  }
  .tb-btn:disabled {
    opacity: 0.4;
    cursor: default;
  }
  .tb-btn.active {
    border-color: var(--accent);
    color: var(--accent);
  }
  #page_input {
    width: 44px;
    height: 26px;
    padding: 0 5px;
    text-align: center;
    background: var(--btn-bg);
    color: var(--fg);
    border: 1px solid var(--btn-border);
    border-radius: 5px;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }
  #page_input::-webkit-inner-spin-button,
  #page_input::-webkit-outer-spin-button {
    -webkit-appearance: none;
    margin: 0;
  }
  #page_count, #zoom_label {
    color: var(--muted);
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }
  #zoom_label {
    min-width: 44px;
    text-align: center;
    color: var(--fg);
  }
  #viewer_scroll {
    height: calc(100% - 38px);
    overflow: auto;
    padding: 18px 14px 36px;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 14px;
  }
  .pdf-page {
    position: relative;
    background: #ffffff;
    box-shadow: var(--page-shadow);
    border-radius: 2px;
    flex-shrink: 0;
    overflow: hidden;
  }
  body.dark .pdf-page {
    background: #141414;
  }
  .pdf-page canvas {
    display: block;
    width: 100%;
    height: 100%;
    transition: filter 0.18s ease;
  }
  body.dark .pdf-page canvas {
    filter: invert(0.92) hue-rotate(180deg) brightness(0.94) contrast(0.96);
  }
  .pdf-page .textLayer {
    position: absolute;
    inset: 0;
    line-height: 1;
    opacity: 1;
  }
  .pdf-page .textLayer ::selection {
    background: var(--sel-bg);
    color: transparent;
  }
  .pdf-page .annot-layer {
    position: absolute;
    inset: 0;
    pointer-events: none;
  }
  .pdf-page .annot-layer a {
    position: absolute;
    pointer-events: auto;
    display: block;
    border-radius: 2px;
  }
  .pdf-page .annot-layer a:hover {
    background: rgba(59, 130, 246, 0.14);
  }
  #status_msg {
    margin: 48px auto;
    padding: 14px 18px;
    color: var(--muted);
    font-size: 13.5px;
    text-align: center;
    max-width: 520px;
  }
  #status_msg a {
    color: var(--accent);
  }
  #fallback_frame {
    width: 100%;
    height: calc(100% - 38px);
    border: 0;
    display: none;
    background: #fff;
  }
  body.dark #fallback_frame {
    filter: invert(0.9) hue-rotate(180deg) brightness(0.95);
  }
</style>
</head>
<body>
<div id="toolbar">
  <div class="tb-group">
    <button type="button" class="tb-btn" id="prev_btn" title="Previous page">&lsaquo;</button>
    <input type="number" id="page_input" min="1" value="1" aria-label="Page number">
    <span id="page_count">/ &ndash;</span>
    <button type="button" class="tb-btn" id="next_btn" title="Next page">&rsaquo;</button>
  </div>
  <div class="tb-group">
    <button type="button" class="tb-btn" id="zoom_out_btn" title="Zoom out">&minus;</button>
    <button type="button" class="tb-btn" id="zoom_label" title="Reset to fit width">Fit</button>
    <button type="button" class="tb-btn" id="zoom_in_btn" title="Zoom in">+</button>
    <button type="button" class="tb-btn" id="fit_btn" title="Fit page width">Fit</button>
  </div>
  <div class="tb-group">
    <a class="tb-link" id="raw_link" href="__PDF_SRC__" target="_blank" rel="noopener" title="Open raw PDF in new tab">&#8599; Raw</a>
  </div>
</div>
<div id="viewer_scroll"><div id="status_msg">Loading PDF&hellip;</div></div>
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

  function setDark(on) {
    document.documentElement.classList.toggle("dark", !!on);
    document.body.classList.toggle("dark", !!on);
  }
  try { setDark(localStorage.getItem(DARK_KEY) === "1"); } catch (e) {}
  window.addEventListener("message", (ev) => {
    if (ev.origin !== window.location.origin) return;
    if (ev.data && ev.data.type === "live-mat-dark") setDark(ev.data.dark);
  });
  window.addEventListener("storage", (ev) => {
    if (ev.key === DARK_KEY) setDark(ev.newValue === "1");
  });

  function showFallback(reason) {
    scrollEl.style.display = "none";
    fallbackEl.style.display = "block";
    fallbackEl.src = PDF_URL;
    if (reason) console.warn("PDF.js fallback:", reason);
  }

  if (typeof pdfjsLib === "undefined") {
    showFallback("pdfjsLib failed to load (offline or blocked CDN)");
    return;
  }

  try {
    const workerBlob = new Blob([`importScripts("${WORKER_CDN}");`], { type: "text/javascript" });
    pdfjsLib.GlobalWorkerOptions.workerSrc = URL.createObjectURL(workerBlob);
  } catch (e) {
    pdfjsLib.GlobalWorkerOptions.workerSrc = WORKER_CDN;
  }

  let pdfDoc = null;
  let numPages = 0;
  let currentPage = 1;
  let fitMode = true;
  let scale = 1.25;
  let basePageWidth = 612;
  let pages = [];
  let io = null;
  let renderGen = 0;
  let textQueueRunning = false;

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
        const x1 = Math.min(rect[0], rect[2]);
        const y1 = Math.min(rect[1], rect[3]);
        const w = Math.abs(rect[2] - rect[0]);
        const h = Math.abs(rect[3] - rect[1]);
        const a = document.createElement("a");
        a.style.left = x1 + "px";
        a.style.top = y1 + "px";
        a.style.width = w + "px";
        a.style.height = h + "px";
        if (ann.url) {
          a.href = ann.url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.title = ann.url;
        } else if (ann.dest) {
          a.href = "#";
          a.addEventListener("click", async (ev) => {
            ev.preventDefault();
            try {
              const dest = typeof ann.dest === "string" ? await pdfDoc.getDestination(ann.dest) : ann.dest;
              if (dest && dest[0]) {
                const targetIdx = await pdfDoc.getPageIndex(dest[0]);
                scrollToPage(targetIdx + 1, "smooth");
              }
            } catch (e) {}
          });
        } else {
          continue;
        }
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
      const textContentSource = page.streamTextContent();
      const task = pdfjsLib.renderTextLayer({
        textContentSource,
        container: entry.textLayer,
        viewport,
        textDivs: [],
      });
      await task.promise;
    } catch (e) {}
  }

  async function renderPage(entry, gen) {
    if (!pdfDoc || entry.canvasGen === gen) return;
    if (entry.renderTask) {
      try { entry.renderTask.cancel(); } catch (e) {}
      entry.renderTask = null;
    }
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
      await Promise.all([
        renderTextLayer(entry, page, viewport, gen),
        renderAnnotations(entry, page, viewport),
      ]);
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
        const viewport = page.getViewport({ scale });
        await renderTextLayer(entry, page, viewport, gen);
        await new Promise((r) => setTimeout(r, 10));
      }
    } catch (e) {
    } finally {
      textQueueRunning = false;
    }
  }

  function observePages() {
    if (io) io.disconnect();
    const visibleRatios = new Map();
    io = new IntersectionObserver((entries) => {
      for (const e of entries) {
        const idx = Number(e.target.dataset.page) - 1;
        const entry = pages[idx];
        if (!entry) continue;
        if (e.isIntersecting) {
          visibleRatios.set(entry.num, e.intersectionRatio);
          renderPage(entry, renderGen);
        } else {
          visibleRatios.delete(entry.num);
        }
      }
      let bestPage = currentPage;
      let bestRatio = -1;
      for (const [pnum, ratio] of visibleRatios.entries()) {
        if (ratio > bestRatio || (ratio === bestRatio && pnum < bestPage)) {
          bestRatio = ratio;
          bestPage = pnum;
        }
      }
      if (bestRatio >= 0 && bestPage !== currentPage) {
        currentPage = bestPage;
        updateControls();
      }
    }, {
      root: scrollEl,
      rootMargin: "900px 0px",
      threshold: [0, 0.25, 0.5, 0.75, 1.0],
    });
    for (const entry of pages) io.observe(entry.el);
  }

  async function relayout(preservePage) {
    if (!pdfDoc) return;
    const targetPage = preservePage ? currentPage : 1;
    renderGen += 1;
    const gen = renderGen;
    for (const entry of pages) {
      if (entry.renderTask) {
        try { entry.renderTask.cancel(); } catch (e) {}
        entry.renderTask = null;
      }
      const w = Math.floor(entry.baseW * scale);
      const h = Math.floor(entry.baseH * scale);
      entry.el.style.width = w + "px";
      entry.el.style.height = h + "px";
      entry.el.style.setProperty("--scale-factor", String(scale));
      entry.canvasGen = -1;
      entry.textGen = -1;
      entry.textLayer.innerHTML = "";
      entry.annotLayer.innerHTML = "";
    }
    updateControls();
    observePages();
    if (preservePage && targetPage > 1) {
      pages[targetPage - 1].el.scrollIntoView({ block: "start" });
    }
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
    if (tag === "INPUT" || tag === "TEXTAREA") return;
    if (ev.ctrlKey || ev.metaKey) return;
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
      if (Math.abs(next - scale) > 0.02) {
        scale = next;
        relayout(true);
      }
    }, 150);
  }).observe(scrollEl);

  (async () => {
    try {
      const task = pdfjsLib.getDocument({ url: PDF_URL });
      pdfDoc = await task.promise;
      numPages = pdfDoc.numPages;
      const firstPage = await pdfDoc.getPage(1);
      const firstVp = firstPage.getViewport({ scale: 1 });
      basePageWidth = firstVp.width || 612;
      scale = computeFitScale();

      scrollEl.innerHTML = "";
      pages = [];
      for (let i = 1; i <= numPages; i++) {
        const p = i === 1 ? firstPage : await pdfDoc.getPage(i);
        const vp = p.getViewport({ scale: 1 });
        const el = document.createElement("div");
        el.className = "pdf-page";
        el.dataset.page = String(i);
        el.style.width = Math.floor(vp.width * scale) + "px";
        el.style.height = Math.floor(vp.height * scale) + "px";
        el.style.setProperty("--scale-factor", String(scale));

        const canvas = document.createElement("canvas");
        const textLayer = document.createElement("div");
        textLayer.className = "textLayer";
        const annotLayer = document.createElement("div");
        annotLayer.className = "annot-layer";
        el.appendChild(canvas);
        el.appendChild(textLayer);
        el.appendChild(annotLayer);
        scrollEl.appendChild(el);
        pages.push({
          num: i,
          el,
          canvas,
          textLayer,
          annotLayer,
          baseW: vp.width,
          baseH: vp.height,
          canvasGen: -1,
          textGen: -1,
          renderTask: null,
        });
      }
      pageInput.max = String(numPages);
      updateControls();
      observePages();
      setTimeout(() => fillRemainingTextLayers(renderGen), 450);
    } catch (err) {
      if (statusEl) {
        statusEl.innerHTML = `Could not render with custom viewer. <a href="${PDF_URL}" target="_blank" rel="noopener">Open raw PDF</a>`;
      }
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
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        refresh_state()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/__events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            with LOCK:
                seen = STATE["version"]
            try:
                self.wfile.write(f"retry: 400\n\ndata: {seen}\n\n".encode("utf-8"))
                self.wfile.flush()
                while not RESTART_EVENT.is_set():
                    with LOCK:
                        COND.wait_for(lambda: STATE["version"] != seen or RESTART_EVENT.is_set(), timeout=15)
                        if RESTART_EVENT.is_set():
                            break
                        if STATE["version"] != seen:
                            seen = STATE["version"]
                            self.wfile.write(f"data: {seen}\n\n".encode("utf-8"))
                            self.wfile.flush()
                        else:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        if path == "/__comments":
            with LOCK:
                self.send_json(STATE["comments"])
            return

        if path == "/__pdf_viewer":
            qs = urllib.parse.parse_qs(parsed.query)
            raw_src = (qs.get("src") or [""])[0]
            if not raw_src.startswith("/materials/") or "\\" in raw_src:
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            rel = urllib.parse.unquote(raw_src.lstrip("/"))
            mat_resolved = (TARGET_DIR / "materials").resolve()
            candidate = (TARGET_DIR.resolve() / rel).resolve()
            if (
                not candidate.is_relative_to(mat_resolved)
                or not candidate.is_file()
                or candidate.suffix.lower() != ".pdf"
            ):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            safe_src = "/materials/" + urllib.parse.quote(candidate.relative_to(mat_resolved).as_posix())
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
            git_dir = TARGET_DIR / ".git"
            if not GIT_ENABLED or not git_dir.is_dir():
                self.send_json({"error": "No Git repository for this project"}, status=404)
                return
            slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", TARGET_DIR.name or "document").strip("-") or "document"
            tmp_zip = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
                    tmp_zip = Path(tf.name)
                with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    if TARGET_FILE.is_file():
                        zf.write(TARGET_FILE, arcname=f"{slug}/{TARGET_FILE.name}")
                    for root, _, files in os.walk(git_dir):
                        for fn in files:
                            fp = Path(root) / fn
                            rel_p = fp.relative_to(TARGET_DIR)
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
            if not chrome_bin or not TARGET_FILE.is_file():
                self.send_json({"error": "Headless Chromium not found"}, status=501)
                return
            qs = urllib.parse.parse_qs(parsed.query)
            font_map = {
                "times": '"Times New Roman", Times, serif',
                "georgia": 'Georgia, "Times New Roman", serif',
                "garamond": '"EB Garamond", Garamond, Georgia, serif',
                "arial": "Arial, Helvetica, sans-serif",
                "helvetica": '"Helvetica Neue", Helvetica, Arial, sans-serif',
                "system": 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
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

            slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", TARGET_DIR.name or "document").strip("-") or "document"
            tmp_pdf = None
            tmp_html = None
            try:
                source_uri = TARGET_FILE.resolve().as_uri()
                if page_rules or override_rules:
                    base_href = TARGET_FILE.resolve().parent.as_uri() + "/"
                    css_parts = []
                    if page_rules:
                        css_parts.append(f"@page {{ {' '.join(page_rules)} }}")
                    if override_rules:
                        joined = " ".join(override_rules)
                        css_parts.append(f"body, main.document {{ {joined} }}")
                    inject = f'<base href="{html.escape(base_href, quote=True)}"><style>' + " ".join(css_parts) + "</style>"
                    src_html = TARGET_FILE.read_text(encoding="utf-8", errors="replace")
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

        if path in ("/", "/index.html", f"/{TARGET_FILE.name}"):
            qs = urllib.parse.parse_qs(parsed.query)
            rev = qs.get("rev", [None])[0]
            data = render_page(rev).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        rel = urllib.parse.unquote(path.lstrip("/"))
        if rel:
            base_resolved = TARGET_DIR.resolve()
            candidate = (base_resolved / rel).resolve()
            if rel.startswith("materials/"):
                mat_resolved = (TARGET_DIR / "materials").resolve()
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
        refresh_state()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/__comments":
            body = self.read_json_body()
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
            with LOCK:
                STATE["comments"].append(new_comment)
                save_comments_locked()
                comments = list(STATE["comments"])
            self.send_json(comments, status=201)
            return

        m_reply = re.match(r"^/__comments/([^/]+)/reply$", path)
        if m_reply:
            cid = urllib.parse.unquote(m_reply.group(1))
            body = self.read_json_body()
            content = (body.get("content") or "").strip()
            if not content:
                self.send_json({"error": "content required"}, status=400)
                return
            with LOCK:
                target = next((c for c in STATE["comments"] if c.get("id") == cid), None)
                if not target:
                    self.send_json({"error": "not found"}, status=404)
                    return
                target.setdefault("replies", []).append({
                    "id": f"r-{uuid.uuid4().hex[:8]}",
                    "author": (body.get("author") or DEFAULT_AUTHOR).strip(),
                    "createdTime": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "content": content,
                })
                save_comments_locked()
                comments = list(STATE["comments"])
            self.send_json(comments)
            return

        m_res = re.match(r"^/__comments/([^/]+)/resolve$", path)
        if m_res:
            cid = urllib.parse.unquote(m_res.group(1))
            with LOCK:
                target = next((c for c in STATE["comments"] if c.get("id") == cid), None)
                if not target:
                    self.send_json({"error": "not found"}, status=404)
                    return
                target["resolved"] = not bool(target.get("resolved"))
                save_comments_locked()
                comments = list(STATE["comments"])
            self.send_json(comments)
            return

        self.send_error(404)

    def do_DELETE(self):
        refresh_state()
        parsed = urllib.parse.urlparse(self.path)
        m_del = re.match(r"^/__comments/([^/]+)$", parsed.path)
        if m_del:
            cid = urllib.parse.unquote(m_del.group(1))
            with LOCK:
                before = len(STATE["comments"])
                STATE["comments"] = [c for c in STATE["comments"] if c.get("id") != cid]
                if len(STATE["comments"]) == before:
                    self.send_json({"error": "not found"}, status=404)
                    return
                save_comments_locked()
                comments = list(STATE["comments"])
            self.send_json(comments)
            return

        self.send_error(404)

    def log_message(self, format, *args):
        pass


class ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def resolve_target(project_arg: str):
    p = Path(project_arg).expanduser().resolve()
    if p.is_file():
        return p.parent, p
    # Directory: prefer index.html, otherwise first .html file
    idx = p / "index.html"
    if idx.exists():
        return p, idx
    htmls = sorted(p.glob("*.html"))
    if htmls:
        return p, htmls[0]
    return p, idx


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Live-reload HTML editor preview with diff history and comments.")
    parser.add_argument(
        "target",
        nargs="?",
        default=str(BASE_DIR / "example"),
        help="Directory containing index.html (or path to an HTML file).",
    )
    parser.add_argument("--port", type=int, default=PORT, help="Port to bind (default: 8765 or $PORT).")
    parser.add_argument("--author", default=DEFAULT_AUTHOR, help="Default author name for new comments/replies.")
    args = parser.parse_args()

    TARGET_DIR, TARGET_FILE = resolve_target(args.target)
    COMMENTS_FILE = TARGET_DIR / "comments.json"
    PORT = args.port
    DEFAULT_AUTHOR = args.author

    ensure_git_repo()
    with LOCK:
        load_git_history_locked()
    refresh_state()
    threading.Thread(target=watcher, daemon=True).start()
    with ReusableTCPServer(("127.0.0.1", PORT), LiveHandler) as httpd:
        HTTPD = httpd
        print(
            f"Serving {TARGET_FILE} (+ {COMMENTS_FILE.name}) with SSE + history + comments at http://127.0.0.1:{PORT}/",
            flush=True,
        )
        httpd.serve_forever()
    if RESTART_EVENT.is_set():
        os.execv(sys.executable, [sys.executable, *sys.argv])
