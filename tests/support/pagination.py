"""Pagination integrity, width-parity, discardable-gap, and line-level conservation checks."""

import math


PAGINATION_INSPECT_JS = r"""(() => {
  const doc = window.__ld && window.__ld.getDraftDoc();
  if (!doc) return { error: 'missing draft iframe doc' };
  const source = doc.getElementById('__ld_source');
  const sheetsRoot = doc.querySelector('.ld-sheets');
  if (!source || !sheetsRoot) return { error: 'missing #__ld_source or .ld-sheets' };

  const sourceRect = source.getBoundingClientRect();
  const sourceStyle = doc.defaultView.getComputedStyle(source);
  const sourceContentW = sourceRect.width
    - (parseFloat(sourceStyle.paddingLeft) || 0)
    - (parseFloat(sourceStyle.paddingRight) || 0)
    - (parseFloat(sourceStyle.borderLeftWidth) || 0)
    - (parseFloat(sourceStyle.borderRightWidth) || 0);
  const totalContentH = Math.max(0, sourceRect.height);

  const sheetEls = Array.from(sheetsRoot.querySelectorAll('.ld-sheet'));
  const sheets = sheetEls.map((sheet, i) => {
    const vp = sheet.querySelector('.ld-sheet-viewport');
    const clone = sheet.querySelector('.ld-sheet-clone');
    const footerEl = sheet.querySelector('.ld-sheet-footer');
    const sStyle = doc.defaultView.getComputedStyle(sheet);
    const sPadTop = parseFloat(sStyle.paddingTop) || 0;
    const sPadBottom = parseFloat(sStyle.paddingBottom) || 0;
    const sPadLeft = parseFloat(sStyle.paddingLeft) || 0;
    const sPadRight = parseFloat(sStyle.paddingRight) || 0;
    const borderL = parseFloat(sStyle.borderLeftWidth) || 0;
    const borderR = parseFloat(sStyle.borderRightWidth) || 0;
    const sheetH = parseFloat(sStyle.height) || sheet.getBoundingClientRect().height;
    const sheetW = parseFloat(sStyle.width) || sheet.getBoundingClientRect().width;
    const innerContentW = sheetW - sPadLeft - sPadRight - borderL - borderR;
    const pageContentH = Math.max(200, sheetH - sPadTop - sPadBottom);
    const vpH = vp ? parseFloat(doc.defaultView.getComputedStyle(vp).height) : 0;
    let start = 0;
    if (clone) {
      const tr = doc.defaultView.getComputedStyle(clone).transform;
      if (tr && tr !== 'none') {
        start = -new DOMMatrixReadOnly(tr).m42;
      }
    }
    const end = start + vpH;
    const vr = vp ? vp.getBoundingClientRect() : null;
    const fr = footerEl ? footerEl.getBoundingClientRect() : null;
    const sr = sheet.getBoundingClientRect();
    const footerOverlapsVp = !!(vr && fr && fr.top < vr.bottom - 1 && fr.bottom > vr.top + 1);

    let visibleContentCount = 0;
    if (vp && clone && vr) {
      const topBound = Math.max(vr.top, sr.top);
      const botBound = Math.min(vr.bottom, sr.bottom);
      const leftBound = Math.max(vr.left, sr.left);
      const rightBound = Math.min(vr.right, sr.right);
      const range = doc.createRange();
      const tw = doc.createTreeWalker(clone, NodeFilter.SHOW_TEXT, {
        acceptNode(node) {
          if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
          const p = node.parentElement;
          if (!p) return NodeFilter.FILTER_REJECT;
          if (p.closest('hr.page-break, script, style')) return NodeFilter.FILTER_REJECT;
          if (doc.defaultView.getComputedStyle(p).display === 'none') return NodeFilter.FILTER_REJECT;
          return NodeFilter.FILTER_ACCEPT;
        },
      });
      let tn;
      while ((tn = tw.nextNode())) {
        range.selectNodeContents(tn);
        const rects = range.getClientRects();
        for (let ri = 0; ri < rects.length; ri++) {
          const r = rects[ri];
          if (r.width < 1 || r.height < 1) continue;
          const ovH = Math.min(r.bottom, botBound) - Math.max(r.top, topBound);
          const ovW = Math.min(r.right, rightBound) - Math.max(r.left, leftBound);
          if (ovW >= 1 && ovH >= Math.min(r.height * 0.5, 4.0)) {
            visibleContentCount += 1;
            break;
          }
        }
      }
      for (const el of clone.querySelectorAll('img, svg, canvas, video, hr:not(.page-break)')) {
        if (doc.defaultView.getComputedStyle(el).display === 'none') continue;
        const r = el.getBoundingClientRect();
        if (r.width < 1 || r.height < 1) continue;
        const ovH = Math.min(r.bottom, botBound) - Math.max(r.top, topBound);
        const ovW = Math.min(r.right, rightBound) - Math.max(r.left, leftBound);
        if (ovW >= 1 && ovH >= Math.min(r.height * 0.5, 4.0)) {
          visibleContentCount += 1;
        }
      }
    }

    return {
      index: i,
      footer: footerEl ? footerEl.textContent.trim() : null,
      sheetW,
      sheetH,
      innerContentW,
      borderL,
      borderR,
      pageContentH,
      vpH,
      start,
      end,
      hasVp: !!vp,
      hasClone: !!clone,
      footerOverlapsVp,
      visibleContentCount,
    };
  });

  // Verify any discarded inter-sheet gap (s[i].end, s[i+1].start) contains zero painted text/media in #__ld_source
  const gapViolations = [];
  const sourceRects = [];
  const srcRange = doc.createRange();
  const srcTw = doc.createTreeWalker(source, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
      const p = node.parentElement;
      if (!p || p.closest('hr.page-break, script, style')) return NodeFilter.FILTER_REJECT;
      if (doc.defaultView.getComputedStyle(p).display === 'none') return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  let stn;
  while ((stn = srcTw.nextNode())) {
    srcRange.selectNodeContents(stn);
    for (const r of srcRange.getClientRects()) {
      if (r.width >= 1 && r.height >= 1) {
        sourceRects.push({ top: r.top - sourceRect.top, bottom: r.bottom - sourceRect.top });
      }
    }
  }
  for (let i = 0; i + 1 < sheets.length; i++) {
    const gapStart = sheets[i].end;
    const gapEnd = sheets[i + 1].start;
    if (gapEnd > gapStart + 1.0) {
      for (const r of sourceRects) {
        const mid = (r.top + r.bottom) / 2;
        if (mid > gapStart + 1.0 && mid < gapEnd - 1.0) {
          gapViolations.push({ afterSheet: i, gapStart, gapEnd, rect: r });
          break;
        }
      }
    }
  }

  // Check screen-space visibility of every [data-probe] inside each sheet clone
  const origProbes = Array.from(source.querySelectorAll('[data-probe]')).map((el) => el.getAttribute('data-probe'));
  const sheetRects = sheetEls.map((sheet) => {
    const vp = sheet.querySelector('.ld-sheet-viewport');
    const vr = vp ? vp.getBoundingClientRect() : null;
    const sr = sheet.getBoundingClientRect();
    const map = {};
    for (const el of sheet.querySelectorAll('.ld-sheet-clone [data-probe]')) {
      const id = el.getAttribute('data-probe');
      const range = doc.createRange();
      range.selectNodeContents(el);
      const rects = Array.from(range.getClientRects()).filter((r) => r.width >= 1 && r.height >= 1);
      if (!rects.length) {
        const er = el.getBoundingClientRect();
        if (er.width >= 1 && er.height >= 1) rects.push(er);
      }
      if (!vr || !rects.length) continue;
      const topBound = Math.max(vr.top, sr.top);
      const botBound = Math.min(vr.bottom, sr.bottom);
      const leftBound = Math.max(vr.left, sr.left);
      const rightBound = Math.min(vr.right, sr.right);
      let visibleCount = 0;
      let fullyVisible = true;
      let horizClipped = false;
      for (const r of rects) {
        const ovH = Math.min(r.bottom, botBound) - Math.max(r.top, topBound);
        const ovW = Math.min(r.right, rightBound) - Math.max(r.left, leftBound);
        const minNeedH = Math.min(r.height, 4) * 0.5;
        if (ovH >= minNeedH && ovW >= 1) {
          visibleCount += 1;
          if (ovH < r.height - 2.5) fullyVisible = false;
          if (ovW < r.width - 2.5) {
            fullyVisible = false;
            horizClipped = true;
          }
        } else {
          fullyVisible = false;
        }
      }
      if (visibleCount > 0) {
        map[id] = { visibleCount, totalRects: rects.length, fullyVisible, horizClipped };
      }
    }
    return map;
  });

  const probeVisibility = {};
  for (const id of origProbes) {
    const pages = [];
    for (let i = 0; i < sheetRects.length; i++) {
      if (sheetRects[i][id]) pages.push({ page: i, ...sheetRects[i][id] });
    }
    probeVisibility[id] = pages;
  }

  return {
    sourceContentW,
    totalContentH,
    sheets,
    gapViolations,
    origProbes,
    probeVisibility,
  };
})()"""


TEXT_CONSERVATION_JS = r"""(() => {
  const doc = window.__ld && window.__ld.getDraftDoc();
  if (!doc) return { error: 'missing draft iframe doc' };
  const source = doc.getElementById('__ld_source');
  const sheetsRoot = doc.querySelector('.ld-sheets');
  if (!source || !sheetsRoot) return { error: 'missing #__ld_source or .ld-sheets' };

  const sheetEls = Array.from(sheetsRoot.querySelectorAll('.ld-sheet'));
  const vpBounds = sheetEls.map((sheet) => {
    const vp = sheet.querySelector('.ld-sheet-viewport');
    const vr = vp.getBoundingClientRect();
    const sr = sheet.getBoundingClientRect();
    return {
      top: Math.max(vr.top, sr.top),
      bottom: Math.min(vr.bottom, sr.bottom),
      left: Math.max(vr.left, sr.left),
      right: Math.min(vr.right, sr.right),
      clone: sheet.querySelector('.ld-sheet-clone'),
    };
  });

  function collectVisibleTextNodes(root) {
    const out = [];
    const w = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
        const p = node.parentElement;
        if (!p || p.closest('hr.page-break, script, style')) return NodeFilter.FILTER_REJECT;
        if (doc.defaultView.getComputedStyle(p).display === 'none') return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    let n;
    while ((n = w.nextNode())) out.push(n);
    return out;
  }

  const origTexts = collectVisibleTextNodes(source);
  const cloneTextLists = vpBounds.map((b) => collectVisibleTextNodes(b.clone));
  const missingLines = [];
  const duplicatedLines = [];
  const clipped = [];
  let checkedLines = 0;
  const range = doc.createRange();

  for (let i = 0; i < origTexts.length; i++) {
    const label = origTexts[i].nodeValue.trim().slice(0, 48);
    range.selectNodeContents(origTexts[i]);
    const srcRects = Array.from(range.getClientRects()).filter((r) => r.width >= 1 && r.height >= 1);
    if (!srcRects.length) continue;

    // For every rendered line rect of this text node, count how many sheets display it visibly.
    const perSheetRects = vpBounds.map((b, s) => {
      const node = cloneTextLists[s][i];
      if (!node) return [];
      range.selectNodeContents(node);
      return Array.from(range.getClientRects()).filter((r) => r.width >= 1 && r.height >= 1);
    });

    for (let li = 0; li < srcRects.length; li++) {
      checkedLines += 1;
      let visibleSheets = 0;
      let partialClip = null;
      for (let s = 0; s < vpBounds.length; s++) {
        const r = perSheetRects[s][li];
        if (!r) continue;
        const b = vpBounds[s];
        const ovH = Math.min(r.bottom, b.bottom) - Math.max(r.top, b.top);
        const ovW = Math.min(r.right, b.right) - Math.max(r.left, b.left);
        if (ovH >= Math.min(r.height, 4) * 0.5 && ovW >= 1) {
          visibleSheets += 1;
          if (ovW < r.width - 3.0) {
            partialClip = { label, sheet: s, ovW: Math.round(ovW), w: Math.round(r.width) };
          }
        }
      }
      if (visibleSheets === 0) {
        missingLines.push({ idx: i, line: li, text: label });
      } else if (visibleSheets > 1) {
        duplicatedLines.push({ idx: i, line: li, sheets: visibleSheets, text: label });
      }
      if (partialClip) clipped.push(partialClip);
    }
  }

  return {
    checked: checkedLines,
    missing: missingLines.slice(0, 10),
    missingCount: missingLines.length,
    duplicated: duplicatedLines.slice(0, 10),
    duplicatedCount: duplicatedLines.length,
    clipped: clipped.slice(0, 10),
    clippedCount: clipped.length,
  };
})()"""


def assert_pagination_integrity(
    tc,
    cdp,
    *,
    allow_forced_break_gaps: bool = False,
    expect_probes: list[str] | None = None,
    require_exact_one_sheet_for_probes: bool = True,
    require_fully_visible: bool = True,
    check_min_pages: bool = True,
    label: str = "pagination",
):
    data = cdp.eval_json(PAGINATION_INSPECT_JS)
    tc.assertNotIn("error", data, f"[{label}] {data}")
    sheets = data["sheets"]
    total_h = data["totalContentH"]
    source_w = data["sourceContentW"]

    tc.assertGreaterEqual(len(sheets), 1, f"[{label}] expected >= 1 sheet, got 0")
    ctx = f"[{label}] totalContentH={total_h:.2f} sourceW={source_w:.2f} sheets={[(s['index'], round(s['start'],1), round(s['end'],1), round(s['pageContentH'],1)) for s in sheets]}"

    # Zero-border four-box measured-vs-displayed width parity
    for i, s in enumerate(sheets):
        tc.assertEqual(s["borderL"], 0, f"sheet {i} must use box-shadow (0px border): {ctx}")
        tc.assertEqual(s["borderR"], 0, f"sheet {i} must use box-shadow (0px border): {ctx}")
        tc.assertLessEqual(
            abs(source_w - s["innerContentW"]),
            0.5,
            f"sheet {i} width mismatch: sourceW={source_w:.2f} vs sheetInnerW={s['innerContentW']:.2f}: {ctx}",
        )

    tc.assertEqual(
        data["gapViolations"],
        [],
        f"discarded inter-sheet gap hid painted content: {data['gapViolations'][:3]}: {ctx}",
    )

    n = len(sheets)
    for i, s in enumerate(sheets):
        tc.assertTrue(s["hasVp"] and s["hasClone"], f"sheet {i} missing vp/clone: {ctx}")
        tc.assertTrue(math.isfinite(s["start"]) and math.isfinite(s["end"]), f"sheet {i} non-finite interval: {ctx}")
        tc.assertGreater(s["end"] - s["start"], 0.5, f"sheet {i} non-positive height: {ctx}")
        tc.assertLessEqual(
            s["vpH"],
            s["pageContentH"] + 0.55,
            f"sheet {i} viewport ({s['vpH']:.2f}) exceeds pageContentH+0.5 ({s['pageContentH']+0.5:.2f}): {ctx}",
        )
        tc.assertGreaterEqual(s["visibleContentCount"], 1, f"sheet {i} is blank (0 visible content nodes): {ctx}")
        tc.assertFalse(s["footerOverlapsVp"], f"sheet {i} footer overlaps page viewport: {ctx}")
        tc.assertEqual(s["footer"], f"Page {i + 1} / {n}", f"sheet {i} bad footer {s['footer']!r}: {ctx}")
        if i + 1 < n:
            nxt = sheets[i + 1]
            tc.assertGreater(nxt["start"], s["start"], f"sheet {i+1} did not advance past sheet {i}: {ctx}")
            tc.assertGreaterEqual(
                nxt["start"],
                s["end"] - 0.5,
                f"overlap between sheet {i} (end={s['end']:.2f}) and sheet {i+1} (start={nxt['start']:.2f}): {ctx}",
            )

    if check_min_pages and not allow_forced_break_gaps:
        page_cap = sheets[0]["pageContentH"] + 8.0
        # Account for discardable gaps cleanly by comparing covered vertical span against cap
        covered = sum(s["end"] - s["start"] for s in sheets)
        min_pages = math.ceil(max(1.0, covered - 2.0) / page_cap)
        tc.assertGreaterEqual(n, min_pages, f"too few sheets ({n} < {min_pages}): {ctx}")

    probes = expect_probes if expect_probes is not None else data["origProbes"]
    if probes:
        vis = data["probeVisibility"]
        missing = [pid for pid in probes if not vis.get(pid)]
        tc.assertEqual(missing, [], f"missing probes (first 5: {missing[:5]}): {ctx}")
        first_pages = []
        for pid in probes:
            pages = vis[pid]
            if require_exact_one_sheet_for_probes:
                tc.assertEqual(
                    len(pages),
                    1,
                    f"probe {pid!r} expected on exactly 1 sheet, seen on {pages}: {ctx}",
                )
            if require_fully_visible:
                p0 = pages[0]
                if len(pages) == 1:
                    tc.assertTrue(
                        p0["fullyVisible"],
                        f"probe {pid!r} partially clipped on page {p0['page']}: {p0}: {ctx}",
                    )
                    tc.assertEqual(
                        p0["visibleCount"],
                        p0["totalRects"],
                        f"probe {pid!r} missing line rects ({p0['visibleCount']}/{p0['totalRects']}): {ctx}",
                    )
                else:
                    for sp in pages:
                        tc.assertFalse(
                            sp["horizClipped"],
                            f"probe {pid!r} horizontally clipped on page {sp['page']}: {sp}: {ctx}",
                        )
            first_pages.append(pages[0]["page"])
        for idx in range(len(first_pages) - 1):
            tc.assertLessEqual(
                first_pages[idx],
                first_pages[idx + 1],
                f"probe order regressed between {probes[idx]!r} (p{first_pages[idx]}) and {probes[idx+1]!r} (p{first_pages[idx+1]}): {ctx}",
            )

    tc.assertEqual(cdp.exceptions, [], f"[{label}] JS exceptions: {cdp.exceptions}")
    return data


def assert_text_conservation(tc, cdp, label: str = "conservation"):
    res = cdp.eval_json(TEXT_CONSERVATION_JS)
    tc.assertNotIn("error", res, f"[{label}] {res}")
    tc.assertGreater(res["checked"], 0, f"[{label}] checked 0 text lines")
    tc.assertEqual(
        res["missingCount"],
        0,
        f"[{label}] {res['missingCount']} text lines invisible across all sheets: {res['missing']}",
    )
    tc.assertEqual(
        res["duplicatedCount"],
        0,
        f"[{label}] {res['duplicatedCount']} text lines duplicated across multiple sheets: {res['duplicated']}",
    )
    tc.assertEqual(
        res["clippedCount"],
        0,
        f"[{label}] {res['clippedCount']} text lines horizontally clipped: {res['clipped']}",
    )
    return res
