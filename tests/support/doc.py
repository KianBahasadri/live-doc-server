"""Clean test adapter for the iframe-isolated Live Doc Server shell."""

import json


def wait_ready(client, timeout: float = 6.0):
    """Wait until shell boot, pending rAF renders, and draft iframe load all settle."""
    client.wait_until(
        lambda: client.eval_json(
            "Boolean(window.__ld && window.__ld.ready && window.__ld.getDraftDoc() && window.__ld.getDraftDoc().getElementById('__ld_source'))"
        ),
        "window.__ld.ready and #__ld_source loaded",
        timeout=timeout,
    )
    client.wait_layout_stable()


def wait_render_after(client, action_js: str, timeout: float = 6.0):
    """Run an action on the shell and wait for window.__ld.seq to advance and settle."""
    prev_seq = client.eval_json("window.__ld ? window.__ld.seq : 0")
    result = client.eval_json(action_js)
    client.wait_until(
        lambda: client.eval_json(f"Boolean(window.__ld && window.__ld.ready && window.__ld.seq > {int(prev_seq)})"),
        f"render seq > {prev_seq}",
        timeout=timeout,
    )
    client.wait_layout_stable()
    return result


def doc_eval(client, body_js: str):
    """Evaluate a JS expression with (doc, win, source) bound to iframe#__draft_frame."""
    wrapped = (
        "(() => {"
        "  const doc = window.__ld && window.__ld.getDraftDoc();"
        "  if (!doc) throw new Error('draft iframe document not loaded');"
        "  const win = doc.defaultView;"
        "  const source = doc.getElementById('__ld_source');"
        f"  return ({body_js});"
        "})()"
    )
    return client.eval_json(wrapped)


def turn_pages_on(client, timeout: float = 6.0):
    """Enable Pages: On mode and wait for sheets and layout to stabilize."""
    wait_ready(client, timeout=timeout)
    if not client.eval_json("Boolean(window.__ld && window.__ld.snapshot().pagesOn)"):
        wait_render_after(client, "(document.getElementById('__page_breaks_btn').click(), true)", timeout=timeout)
    client.wait_until(
        lambda: client.eval_json(
            "Boolean(window.__ld && window.__ld.ready && window.__ld.snapshot().pagesOn "
            "&& window.__ld.getDraftDoc() && window.__ld.getDraftDoc().querySelectorAll('.ld-sheet').length >= 1)"
        ),
        "Pages: On active with sheets",
        timeout=timeout,
    )
    client.wait_layout_stable()


def turn_pages_off(client, timeout: float = 6.0):
    """Disable Pages mode and wait for flow layout to stabilize."""
    wait_ready(client, timeout=timeout)
    if client.eval_json("Boolean(window.__ld && window.__ld.snapshot().pagesOn)"):
        wait_render_after(client, "(document.getElementById('__page_breaks_btn').click(), true)", timeout=timeout)
    client.wait_until(
        lambda: client.eval_json(
            "Boolean(window.__ld && window.__ld.ready && !window.__ld.snapshot().pagesOn "
            "&& window.__ld.getDraftDoc() && window.__ld.getDraftDoc().querySelectorAll('.ld-sheet').length === 0)"
        ),
        "Pages: Off active",
        timeout=timeout,
    )
    client.wait_layout_stable()


def drag_select_in_draft(cdp, selector: str, index: int = 0):
    """Scroll an element inside #__draft_frame into view and perform a real CDP mouse drag over its first text line."""
    info = cdp.eval_json(
        f"""(() => {{
            const frame = document.getElementById('__draft_frame');
            const scrollEl = document.getElementById('__doc_scroll');
            const zoomBox = document.getElementById('__zoom_box');
            const doc = window.__ld && window.__ld.getDraftDoc();
            if (!frame || !scrollEl || !zoomBox || !doc) return {{ error: 'missing frame or scrollEl' }};
            const els = Array.from(doc.querySelectorAll({json.dumps(selector)}));
            const el = els[{int(index)}];
            if (!el) return {{ error: 'not found', count: els.length }};

            // Measure element inside iframe and center it inside #__doc_scroll
            const snap = window.__ld.snapshot();
            const scale = snap.effectiveScale || 1;
            const range = doc.createRange();
            range.selectNodeContents(el);
            let rects = Array.from(range.getClientRects()).filter(r => r.width >= 4 && r.height >= 4);
            if (!rects.length) {{
                const er = el.getBoundingClientRect();
                if (er.width >= 4 && er.height >= 4) rects = [er];
            }}
            if (!rects.length) return {{ error: 'no text rects' }};
            const targetRect = rects[0];
            const targetScrollTop = Math.max(0, zoomBox.offsetTop + targetRect.top * scale - scrollEl.clientHeight / 2);
            scrollEl.scrollTop = targetScrollTop;

            // Recompute top-level viewport coordinates after scroll
            const fRect = frame.getBoundingClientRect();
            const r = range.getClientRects()[0] || el.getBoundingClientRect();
            return {{
                sx: fRect.left + (r.left + 2) * scale,
                ex: fRect.left + (r.right - 2) * scale,
                y: fRect.top + (r.top + r.height / 2) * scale,
                text: (el.textContent || '').trim(),
            }};
        }})()"""
    )
    if "error" in info:
        raise AssertionError(f"drag_select_in_draft({selector!r}[{index}]): {info}")
    cdp._mouse("mouseMoved", info["sx"], info["y"])
    cdp._mouse("mousePressed", info["sx"], info["y"], buttons=1)
    cdp._mouse("mouseMoved", (info["sx"] + info["ex"]) / 2, info["y"], buttons=1)
    cdp._mouse("mouseMoved", info["ex"], info["y"], buttons=1)
    cdp._mouse("mouseReleased", info["ex"], info["y"], buttons=0)
    return info
