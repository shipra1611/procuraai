from __future__ import annotations

import asyncio

from app.ai.llm import LLM
from app.extraction.baseline import parse_lines, parse_pdf
from app.extraction.calibration import SCAN_CAL_PATH, Calibrator, features
from app.extraction.llm_extractor import LLMExtractor
from app.extraction.models import ExtractedPO, ExtractionResult
from app.extraction.ocr import OCRUnavailable, is_scanned, ocr_lines, tesseract_available


def _edit1(a: str, b: str) -> bool:
    """True when a and b differ by at most one insertion, deletion or substitution."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = j = d = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        d += 1
        if d > 1:
            return False
        if len(a) > len(b):
            i += 1
        elif len(a) < len(b):
            j += 1
        else:
            i += 1
            j += 1
    return d + (len(a) - i) + (len(b) - j) <= 1


def _doubled(read: str, known: str) -> bool:
    """OCR commonly doubles a character: SKU0001 for SKU001."""
    return len(read) == len(known) + 1 and any(read[i] == read[i + 1] and read[:i] + read[i + 1:] == known
                                              for i in range(len(read) - 1))


def check_skus(po: ExtractedPO, known: set[str]) -> bool:
    """Compare line SKUs with the product master. A SKU that is not in the master but is one edit away from exactly one
    master SKU is repaired (OCR drops, doubles or swaps a character) and the repair is written to the warnings.
    Returns True when every SKU ends up known; unknown SKUs must never be auto-approved."""
    ok = True
    for ln in po.lines:
        if ln.sku is None or ln.sku in known:
            continue
        near = [k for k in known if _edit1(ln.sku, k)]
        if len(near) > 1:   # prefer the explanation OCR actually produces: one doubled character
            near = [k for k in near if _doubled(ln.sku, k)] or near
        if len(near) == 1:
            po.warnings.append(f"sku repaired against product master: {ln.sku} -> {near[0]}")
            ln.sku = near[0]
        else:
            po.warnings.append(f"unknown sku: {ln.sku}")
            ok = False
    return ok


class ExtractionPipeline:
    """Cheap parser first; pay for the LLM only when the calibrated confidence says to.
    Scanned PDFs (no text layer) go through OCR and are scored by a calibrator trained on scans.
    An LLM result (text, or vision for scans) is accepted only if it scores better than the baseline
    under the same calibrator."""

    def __init__(self, calibrator: Calibrator | None = None, llm: LLM | None = None,
                 scan_calibrator: Calibrator | None = None):
        self.cal = calibrator or Calibrator.load()
        self.scan_cal = scan_calibrator or Calibrator.load(SCAN_CAL_PATH)
        self.llm = LLMExtractor(llm) if llm else None

    @staticmethod
    def _score(cal: Calibrator, po: ExtractedPO, matcher=None) -> float:
        sc, mg = 0.0, 0.0
        if matcher is not None and po.supplier_name:
            r = matcher.rank(po.supplier_name, 2)
            if r:
                sc = r[0].score
                mg = r[0].score - (r[1].score if len(r) > 1 else 0.0)
        return cal.proba(features(po, sc, mg))

    async def extract(self, pdf: bytes, matcher=None, known_skus: set[str] | None = None) -> ExtractionResult:
        scanned = False
        try:
            scanned = is_scanned(pdf)
        except Exception:
            pass
        cal, name = (self.scan_cal if scanned else self.cal), "baseline"
        try:
            if scanned:
                if not tesseract_available():
                    raise OCRUnavailable("tesseract is not installed")
                lines, conf = await asyncio.to_thread(ocr_lines, pdf)
                po = parse_lines(lines)
                po.warnings.append(f"scanned document read by OCR (mean word confidence {conf:.2f})")
                name = "baseline+ocr"
            else:
                po = parse_pdf(pdf)
        except OCRUnavailable as e:
            po = ExtractedPO(warnings=[f"scanned document and OCR unavailable: {e}"])
        except Exception as e:  # corrupt / non-PDF input must not crash the worker
            po = ExtractedPO(warnings=[f"unreadable: {type(e).__name__}"])
        skus_ok = check_skus(po, known_skus) if known_skus else True
        p = self._score(cal, po, matcher)
        bad = "unreadable" in "".join(po.warnings)
        if p < cal.t_hi and self.llm is not None and not bad and (not scanned or self.llm.can_read_images):
            try:
                alt = await self.llm.extract(pdf, scanned=scanned)
                alt_ok = check_skus(alt, known_skus) if known_skus else True
                pa = self._score(cal, alt, matcher)
                if pa > p:
                    po, p, skus_ok = alt, pa, alt_ok
                    name = self.llm.name + ("+vision" if scanned else "")
            except Exception as e:
                po.warnings.append(f"llm fallback failed: {type(e).__name__}")
        route = cal.route(p, po)
        if route == "auto" and not skus_ok:
            route = "review"   # a SKU the master does not know can never be auto-accepted
        return ExtractionResult(po=po, confidence=round(p, 4), route=route, extractor=name)
