"""Independent PDF inspection oracle using poppler-utils and Pillow."""

import re
import subprocess
import tempfile
from pathlib import Path

from PIL import Image


def inspect_pdf_bytes(pdf_bytes: bytes, dpi: int = 72) -> dict:
    assert pdf_bytes.startswith(b"%PDF-"), "Bytes do not start with %PDF-"
    with tempfile.TemporaryDirectory(prefix="live-doc-pdf-") as td:
        pdf_path = Path(td) / "doc.pdf"
        pdf_path.write_bytes(pdf_bytes)

        info_out = subprocess.check_output(["pdfinfo", str(pdf_path)], text=True)
        m_pages = re.search(r"^Pages:\s*(\d+)", info_out, re.M)
        m_size = re.search(r"^Page size:\s*([\d.]+)\s*x\s*([\d.]+)\s*pts", info_out, re.M)
        pages = int(m_pages.group(1)) if m_pages else 0
        width_pt = float(m_size.group(1)) if m_size else 0.0
        height_pt = float(m_size.group(2)) if m_size else 0.0

        full_text = subprocess.check_output(["pdftotext", str(pdf_path), "-"], text=True)
        page_texts = [p for p in full_text.split("\f") if p.strip() != ""]

        prefix = Path(td) / "page"
        subprocess.check_call(
            ["pdftoppm", "-png", "-r", str(dpi), str(pdf_path), str(prefix)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        pngs = sorted(Path(td).glob("page-*.png"))
        nonwhite_ratios = []
        for png in pngs:
            with Image.open(png) as img:
                rgb = img.convert("RGB")
                pixels = list(rgb.get_flattened_data())
                nonwhite = sum(1 for (r, g, b) in pixels if r < 245 or g < 245 or b < 245)
                nonwhite_ratios.append(nonwhite / max(1, len(pixels)))

        return {
            "pages": pages,
            "width_pt": width_pt,
            "height_pt": height_pt,
            "text": full_text,
            "page_texts": page_texts,
            "rendered_pages": len(pngs),
            "page_nonwhite_ratios": nonwhite_ratios,
        }
