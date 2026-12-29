"""Visual regression baseline comparison helpers (Pillow + stdlib)."""

import io
import os
from pathlib import Path

from PIL import Image, ImageChops

BASELINES_DIR = Path(__file__).resolve().parent.parent / "visual" / "baselines"
DIFFS_DIR = Path("/tmp/live-doc-visual-diffs")


def disable_animations(cdp):
    cdp.eval_json(
        """(() => {
            if (!document.getElementById('__test_no_anim')) {
                const st = document.createElement('style');
                st.id = '__test_no_anim';
                st.textContent = '*, *::before, *::after { animation: none !important; transition: none !important; caret-color: transparent !important; }';
                document.head.appendChild(st);
            }
            document.querySelectorAll('.hist-hash').forEach((el, i) => {
                el.textContent = '000000' + (i + 1);
            });
            document.querySelectorAll('.hist-meta').forEach((el) => {
                el.textContent = el.textContent.replace(/^\\d{1,2}:\\d{2}\\s*[AP]M/, '12:00 PM');
            });
            return true;
        })()"""
    )


def compare_with_baseline(
    tc,
    name: str,
    png_bytes: bytes,
    *,
    max_pixel_diff_ratio: float = 0.025,
    max_tile_rgb_delta: float = 25.0,
    channel_tol: int = 28,
    tile_size: int = 64,
):
    baseline_path = BASELINES_DIR / f"{name}.png"
    if os.environ.get("LIVE_DOC_UPDATE_BASELINES") == "1":
        BASELINES_DIR.mkdir(parents=True, exist_ok=True)
        baseline_path.write_bytes(png_bytes)
        return {"updated": True, "path": str(baseline_path)}

    tc.assertTrue(
        baseline_path.is_file(),
        f"Missing visual baseline {baseline_path} (run with LIVE_DOC_UPDATE_BASELINES=1 to generate)",
    )
    expected_bytes = baseline_path.read_bytes()
    with Image.open(io.BytesIO(expected_bytes)) as exp_im, Image.open(io.BytesIO(png_bytes)) as act_im:
        exp = exp_im.convert("RGB")
        act = act_im.convert("RGB")
        if exp.size != act.size:
            out_dir = DIFFS_DIR / name
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "expected.png").write_bytes(expected_bytes)
            (out_dir / "actual.png").write_bytes(png_bytes)
            tc.fail(f"[{name}] Size mismatch: expected {exp.size}, got {act.size} (saved to {out_dir})")

        diff = ImageChops.difference(exp, act)
        diff_pixels = list(diff.get_flattened_data())
        total = max(1, len(diff_pixels))
        changed = sum(1 for (dr, dg, db) in diff_pixels if max(dr, dg, db) > channel_tol)
        changed_ratio = changed / total

        w, h = exp.size
        max_tile_delta = 0.0
        worst_tile = None
        for y in range(0, h, tile_size):
            for x in range(0, w, tile_size):
                box = (x, y, min(w, x + tile_size), min(h, y + tile_size))
                te = list(exp.crop(box).get_flattened_data())
                ta = list(act.crop(box).get_flattened_data())
                tn = max(1, len(te))
                mean_r = abs(sum(p[0] for p in te) - sum(p[0] for p in ta)) / tn
                mean_g = abs(sum(p[1] for p in te) - sum(p[1] for p in ta)) / tn
                mean_b = abs(sum(p[2] for p in te) - sum(p[2] for p in ta)) / tn
                tile_delta = max(mean_r, mean_g, mean_b)
                if tile_delta > max_tile_delta:
                    max_tile_delta = tile_delta
                    worst_tile = box

        if changed_ratio > max_pixel_diff_ratio or max_tile_delta > max_tile_rgb_delta:
            out_dir = DIFFS_DIR / name
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "expected.png").write_bytes(expected_bytes)
            (out_dir / "actual.png").write_bytes(png_bytes)
            # Highlight differing pixels in red over dimmed actual image
            overlay = act.copy()
            ov_data = []
            for (r, g, b), (dr, dg, db) in zip(act.get_flattened_data(), diff_pixels):
                if max(dr, dg, db) > channel_tol:
                    ov_data.append((255, 40, 40))
                else:
                    ov_data.append((r // 2, g // 2, b // 2))
            overlay.putdata(ov_data)
            overlay.save(out_dir / "diff.png")
            tc.fail(
                f"[{name}] Visual regression: changed_ratio={changed_ratio:.4f} "
                f"(max {max_pixel_diff_ratio}), max_tile_delta={max_tile_delta:.1f} "
                f"(max {max_tile_rgb_delta}) at tile {worst_tile}; diff saved to {out_dir}"
            )

        return {"changed_ratio": changed_ratio, "max_tile_delta": max_tile_delta}
