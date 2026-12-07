"""OCR path for scanned (image-only) purchase orders.

Pages are rendered to images and read with Tesseract (CLI, TSV output, so no Python binding is needed).
The recognised words are clustered into rows and passed to the *same* parser as text PDFs.
OCR can misread digits silently, so scanned documents get their own calibrator, trained on scans
(see scripts/eval_extraction.py --scans) whose features include the arithmetic cross-checks
(line tax, sums, totals) that catch most misread numbers.
"""
from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pymupdf

from app.extraction.baseline import rows_from_words

OCR_DPI = 300
MIN_TEXT_CHARS = 40   # fewer characters than this on a page => treat the page as an image


class OCRUnavailable(RuntimeError):
    pass


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def is_scanned(pdf: bytes) -> bool:
    """True when the PDF has (almost) no text layer but does contain page images."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    if doc.page_count == 0:
        return False
    chars = sum(len(p.get_text("text").strip()) for p in doc)
    has_img = any(p.get_images() for p in doc)
    return chars < MIN_TEXT_CHARS * doc.page_count and has_img


def deskew(img, max_deg: float = 2.0, step: float = 0.25):
    """Pick the rotation (within +-max_deg) that makes text rows sharpest (max variance of row ink sums)."""
    import numpy as np
    small = img.resize((img.width // 3, img.height // 3))
    ink = 255 - np.asarray(small, dtype=np.float32)
    best, ang = -1.0, 0.0
    for a in np.arange(-max_deg, max_deg + 1e-9, step):
        r = np.asarray(small.rotate(a, fillcolor=255), dtype=np.float32)
        v = float(np.var((255 - r).sum(axis=1)))
        if v > best:
            best, ang = v, float(a)
    return img.rotate(ang, resample=2, fillcolor=255) if abs(ang) > 1e-9 else img


def preprocess(png: bytes) -> bytes:
    """Median denoise, flatten uneven lighting (divide by a heavily blurred background), then Otsu threshold."""
    import numpy as np
    from PIL import Image, ImageFilter
    img = Image.open(io.BytesIO(png)).convert("L").filter(ImageFilter.MedianFilter(5))
    a = np.asarray(img, dtype=np.float32)
    bg = np.asarray(img.filter(ImageFilter.GaussianBlur(25)), dtype=np.float32)
    a = np.clip(a / np.maximum(bg, 1.0) * 255.0, 0, 255).astype("uint8")
    hist = np.bincount(a.ravel(), minlength=256).astype(np.float64)
    total, sum_all = a.size, float((np.arange(256) * hist).sum())
    wb = sb = 0.0
    best, thr = -1.0, 128
    for t in range(256):
        wb += hist[t]
        if wb == 0 or wb == total:
            continue
        sb += t * hist[t]
        mb, mf = sb / wb, (sum_all - sb) / (total - wb)
        var = wb * (total - wb) * (mb - mf) ** 2
        if var > best:
            best, thr = var, t
    out = Image.fromarray(((a > thr) * 255).astype("uint8"))
    out = deskew(out)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def render_pages(pdf: bytes, dpi: int = OCR_DPI, max_pages: int = 10) -> list[bytes]:
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    return [preprocess(p.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY).tobytes("png")) for p in list(doc)[:max_pages]]


def _tesseract_words(png: bytes, dpi: int) -> tuple[list[tuple], float]:
    """Words as (x0, y0, x1, y1, text) in PDF points, plus mean confidence (0..1)."""
    try:
        r = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "6", "-c", "preserve_interword_spaces=0", "tsv"],
                           input=png, capture_output=True, timeout=60, check=True)
    except FileNotFoundError as e:
        raise OCRUnavailable("tesseract is not installed") from e
    except subprocess.SubprocessError as e:
        raise OCRUnavailable(f"tesseract failed: {type(e).__name__}") from e
    k = 72.0 / dpi
    words, confs = [], []
    for row in csv.DictReader(io.StringIO(r.stdout.decode("utf-8", "replace")), delimiter="\t", quoting=csv.QUOTE_NONE):
        txt = (row.get("text") or "").strip()
        try:
            conf = float(row["conf"])
        except (KeyError, ValueError):
            continue
        if not txt or conf < 0:
            continue
        x, y, w, h = (float(row[c]) * k for c in ("left", "top", "width", "height"))
        words.append((x, y, x + w, y + h, txt))
        confs.append(conf / 100)
    return words, (sum(confs) / len(confs) if confs else 0.0)


_SKU_TOKEN = re.compile(r"\bSKU(?:[\s-]?([0-9OoIl|]{1,6})|([0-9OoIlQDE|SBGZgq]{2,6}))\b")
_CONFUSED = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1", "S": "5", "B": "8", "G": "6", "Z": "2", "g": "9", "q": "9", "Q": "0", "D": "0", "E": "6"})
_STRAY = re.compile(r"(?<=\s)[-.,;|_~'`]{1}(?=\s)")   # lone punctuation specks between words


_MONEY = re.compile(r"(?<![\w.,])(\d{1,3}(?:[.,]\d{2,3})*[.,]\d{2})(?![\w.,])")
_STATE = re.compile(r"((?:State|state code)\s*:\s*)([A-Z0-9]{2})\b")
STATE_CODES = set("AN AP AR AS BR CH CG DD DL GA GJ HR HP JK JH KA KL LA LD MP MH MN ML MZ NL OD PB PY RJ SK TN TS TR UP UK WB".split())
_LOOKALIKE = {"O": "D0Q", "D": "O0", "0": "OD", "I": "L1", "L": "I1", "1": "IL", "S": "5", "5": "S", "B": "8", "8": "B", "Z": "2", "2": "Z"}


def _fix_money(m: re.Match) -> str:
    """Indian/western grouping puts ',' between groups and '.' before the paise. OCR often prints the
    group separators as '.', giving 3.43,297.60 or 86.676.24: restore the grouping, keep the last '.'."""
    tok = m.group(1)
    seps = [c for c in tok if c in ".,"]
    if len(seps) == 1 and seps[0] == "," and len(tok.split(",")[1]) == 2:      # 12,50 -> decimal comma misread
        return tok.replace(",", ".")
    if len(seps) < 2:
        return tok
    head, last = tok[:-3], tok[-3:]            # last separator + 2 paise digits
    if last[0] not in ".,":
        return tok
    return head.replace(".", ",") + "." + last[1:]


def _fix_state(m: re.Match) -> str:
    code = m.group(2)
    if code in STATE_CODES:
        return m.group(0)
    fixes = {code[:i] + alt + code[i + 1:] for i, ch in enumerate(code) for alt in _LOOKALIKE.get(ch, "")}
    valid = fixes & STATE_CODES
    return m.group(1) + (next(iter(valid)) if len(valid) == 1 else code)


def clean_ocr_row(row: str) -> str:
    """Repair confusions that have a known format: SKU digits (SKUO01 -> SKU001), money grouping (3.43,297.60 ->
    3,43,297.60), state codes (OL -> DL). A digit inside an amount is never guessed: arithmetic checks catch those."""
    row = row.replace("§", "5")
    row = _SKU_TOKEN.sub(lambda m: "SKU" + (m.group(1) or m.group(2)).translate(_CONFUSED), row)
    row = re.sub(r"\s{2,}", " ", _STRAY.sub("", row)).strip()
    row = re.sub(r"(\d) (\.\d{2})\b", r"\1\2", row)                    # 20367 .84 -> 20367.84
    row = re.sub(r"(\d{1,3}(?:,\d{2,3})+) (\d{2})\b", r"\1.\2", row)   # 2,19,404 66 -> 2,19,404.66
    row = _MONEY.sub(_fix_money, row)
    return _STATE.sub(_fix_state, row)


def render_color_pages(pdf: bytes, dpi: int = 150, max_pages: int = 4) -> list[bytes]:
    """Page images for a vision model (kept small: cost scales with image size)."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    return [p.get_pixmap(dpi=dpi).tobytes("png") for p in list(doc)[:max_pages]]


def ocr_lines(pdf: bytes) -> tuple[list[str], float]:
    """OCR every page; returns text rows and the mean word confidence."""
    pages = render_pages(pdf)
    out: list[str] = []
    confs: list[float] = []
    for png in pages:
        words, c = _tesseract_words(png, OCR_DPI)
        out.extend(clean_ocr_row(r) for r in rows_from_words(words, tol=5.0))
        confs.append(c)
    return out, (sum(confs) / len(confs) if confs else 0.0)


def ocr_many(pdfs: list[bytes], workers: int = 2) -> list[tuple[list[str], float]]:
    """Batch helper for evals."""
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(ocr_lines, pdfs))
