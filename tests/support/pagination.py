import math


PAGINATION_INSPECT_JS = r"""(() => {
  const main = document.querySelector('body > main.document');
  const pv = document.getElementById('__paged_view');
  if (!main || !pv) return { error: 'missing main or __paged_view' };
  const mainStyle = getComputedStyle(main);
  const padTop = parseFloat(mainStyle.paddingTop) || 0;
  const padBottom = parseFloat(mainStyle.paddingBottom) || 0;
  const mainRect = main.getBoundingClientRect();
  const contentTop = mainRect.top + padTop;
  const contentBottom = mainRect.bottom - padBottom;
  const totalContentH = Math.max(1, contentBottom - contentTop);

  const sheetEls = Array.from(pv.querySelectorAll('.__page_sheet'));
  const sheets = sheetEls.map((sheet, i) => {
    const vp = sheet.querySelector('.__page_viewport');
    const clone = sheet.querySelector('.__page_clone');
    const footerEl = sheet.querySelector('.__page_footer_num');
    const sStyle = getComputedStyle(sheet);
    const sPadTop = parseFloat(sStyle.paddingTop) || 0;
    const sPadBottom = parseFloat(sStyle.paddingBottom) || 0;
    const sheetH = parseFloat(sStyle.height) || sheet.getBoundingClientRect().height;
    const sheetW = parseFloat(sStyle.width) || sheet.getBoundingClientRect().width;
    const pageContentH = Math.max(200, sheetH - sPadTop - sPadBottom);
    const vpH = vp ? parseFloat(getComputedStyle(vp).height) : 0;
    let start = 0;
    if (clone) {
      const tr = getComputedStyle(clone).transform;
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
      const range = document.createRange();
      const tw = document.createTreeWalker(clone, NodeFilter.SHOW_TEXT, {
        acceptNode(node) {
          if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
          const p = node.parentElement;
          if (!p) return NodeFilter.FILTER_REJECT;
          if (p.closest('.__section_wc_bracket, .__section_wc_badge, .__page_gap, .__page_break_line, hr.page-break')) return NodeFilter.FILTER_REJECT;
          if (getComputedStyle(p).display === 'none') return NodeFilter.FILTER_REJECT;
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
        if (el.closest('.__section_wc_bracket, .__section_wc_badge, .__page_gap, .__page_break_line')) continue;
        if (getComputedStyle(el).display === 'none') continue;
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

  // Check screen-space visibility of every [data-probe] inside each sheet clone
  const origProbes = Array.from(main.querySelectorAll('[data-probe]')).map((el) => el.getAttribute('data-probe'));
  const sheetRects = sheetEls.map((sheet) => {
    const vp = sheet.querySelector('.__page_viewport');
    const vr = vp ? vp.getBoundingClientRect() : null;
    const sr = sheet.getBoundingClientRect();
    const map = {};
    for (const el of sheet.querySelectorAll('.__page_clone [data-probe]')) {
      const id = el.getAttribute('data-probe');
      const range = document.createRange();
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
    totalContentH,
    sheets,
    origProbes,
    probeVisibility,
  };
})()"""


TEXT_CONSERVATION_JS = r"""(() => {
  const main = document.querySelector('body > main.document');
  const pv = document.getElementById('__paged_view');
  if (!main || !pv) return { error: 'missing main or __paged_view' };
  const sheetEls = Array.from(pv.querySelectorAll('.__page_sheet'));
  const vpBounds = sheetEls.map((sheet) => {
    const vp = sheet.querySelector('.__page_viewport');
    const vr = vp.getBoundingClientRect();
    const sr = sheet.getBoundingClientRect();
    return {
      top: Math.max(vr.top, sr.top),
      bottom: Math.min(vr.bottom, sr.bottom),
      left: Math.max(vr.left, sr.left),
      right: Math.min(vr.right, sr.right),
      clone: sheet.querySelector('.__page_clone'),
    };
  });

  function collectTextNodes(root) {
    const out = [];
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
        const p = node.parentElement;
        if (!p) return NodeFilter.FILTER_REJECT;
        if (p.closest('.__section_wc_bracket, .__section_wc_badge, .__page_gap, .__page_break_line, hr.page-break')) return NodeFilter.FILTER_REJECT;
        if (getComputedStyle(p).display === 'none') return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    let n;
    while ((n = w.nextNode())) out.push(n);
    return out;
  }

  const origTexts = collectTextNodes(main);
  const cloneTextLists = vpBounds.map((b) => collectTextNodes(b.clone));
  const missing = [];
  const clipped = [];
  let checked = 0;
  const range = document.createRange();

  for (let i = 0; i < origTexts.length; i++) {
    const label = origTexts[i].nodeValue.trim().slice(0, 48);
    let foundVisible = false;
    let partialClip = null;
    for (let s = 0; s < vpBounds.length; s++) {
      const node = cloneTextLists[s][i];
      if (!node) continue;
      range.selectNodeContents(node);
      const rects = Array.from(range.getClientRects()).filter((r) => r.width >= 1 && r.height >= 1);
      if (!rects.length) continue;
      const b = vpBounds[s];
      let vis = 0;
      for (const r of rects) {
        const ovH = Math.min(r.bottom, b.bottom) - Math.max(r.top, b.top);
        const ovW = Math.min(r.right, b.right) - Math.max(r.left, b.left);
        if (ovH >= Math.min(r.height, 4) * 0.5 && ovW >= 1) {
          vis += 1;
          if (ovW < r.width - 3.0) partialClip = { label, sheet: s, ovW: Math.round(ovW), w: Math.round(r.width) };
        }
      }
      if (vis > 0) {
        foundVisible = true;
        break;
      }
    }
    checked += 1;
    if (!foundVisible) missing.push({ idx: i, text: label });
    else if (partialClip) clipped.push(partialClip);
  }
  return { checked, missing: missing.slice(0, 10), missingCount: missing.length, clipped: clipped.slice(0, 10), clippedCount: clipped.length };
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

    tc.assertGreaterEqual(len(sheets), 1, f"[{label}] expected >= 1 sheet, got 0")
    ctx = f"[{label}] totalContentH={total_h:.2f} sheets={[(s['index'], round(s['start'],1), round(s['end'],1), round(s['pageContentH'],1)) for s in sheets]}"

    tc.assertLessEqual(abs(sheets[0]["start"]), 2.5, f"first sheet does not start at 0: {ctx}")

    n = len(sheets)
    for i, s in enumerate(sheets):
        tc.assertTrue(s["hasVp"] and s["hasClone"], f"sheet {i} missing vp/clone: {ctx}")
        tc.assertTrue(math.isfinite(s["start"]) and math.isfinite(s["end"]), f"sheet {i} non-finite interval: {ctx}")
        tc.assertGreater(s["end"], s["start"], f"sheet {i} non-positive height: {ctx}")
        tc.assertLessEqual(
            s["vpH"],
            s["pageContentH"] + 2.0,
            f"sheet {i} viewport ({s['vpH']:.2f}) exceeds pageContentH+2 ({s['pageContentH']+2:.2f}): {ctx}",
        )
        if total_h >= 8.0:
            tc.assertGreaterEqual(s["vpH"], 8.0, f"sheet {i} is a blank sliver ({s['vpH']:.2f}px): {ctx}")
        tc.assertGreaterEqual(s["visibleContentCount"], 1, f"sheet {i} is blank (0 visible content nodes): {ctx}")
        tc.assertFalse(s["footerOverlapsVp"], f"sheet {i} footer overlaps page viewport: {ctx}")
        tc.assertEqual(s["footer"], f"Page {i + 1} / {n}", f"sheet {i} bad footer {s['footer']!r}: {ctx}")
        if i + 1 < n:
            nxt = sheets[i + 1]
            tc.assertGreater(nxt["start"], s["start"], f"sheet {i+1} did not advance past sheet {i}: {ctx}")
            if not allow_forced_break_gaps:
                gap = nxt["start"] - s["end"]
                tc.assertLessEqual(abs(gap), 2.5, f"gap/overlap {gap:.2f}px between sheet {i} and {i+1}: {ctx}")

    tc.assertLessEqual(
        abs(sheets[-1]["end"] - total_h),
        3.5,
        f"last sheet ends at {sheets[-1]['end']:.2f}, expected {total_h:.2f}: {ctx}",
    )

    if check_min_pages and not allow_forced_break_gaps:
        page_cap = sheets[0]["pageContentH"] + 8.0
        min_pages = math.ceil(max(1.0, total_h - 2.0) / page_cap)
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
                    # Spanning probes across pages must not be horizontally clipped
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
    tc.assertGreater(res["checked"], 0, f"[{label}] checked 0 text nodes")
    tc.assertEqual(
        res["missingCount"],
        0,
        f"[{label}] {res['missingCount']} text nodes invisible across all sheets: {res['missing']}",
    )
    tc.assertEqual(
        res["clippedCount"],
        0,
        f"[{label}] {res['clippedCount']} text nodes horizontally clipped: {res['clipped']}",
    )
    return res
