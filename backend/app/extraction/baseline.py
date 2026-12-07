"""Deterministic, template-aware PDF parser. No model calls: this is the cheap first pass
whose output the confidence calibrator scores before any LLM is paid for."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

import pymupdf

from app.extraction.models import ExLine, ExtractedPO

NUM = r"(?:Rs\.?\s*|INR\s*)?([\d,]+(?:\.\d+)?)"
SKU = r"(SKU[\s-]?\d+)"


def rows_from_words(words: list[tuple], tol: float = 3.0) -> list[str]:
    """Cluster positioned words (x0, y0, x1, y1, text) into text rows, left to right.
    Shared by the text-PDF path and the OCR path so both feed the same parser."""
    ws = sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    rows: list[list] = []
    for w in ws:
        yc = (w[1] + w[3]) / 2
        if rows and abs(yc - rows[-1][0]) <= tol:
            rows[-1][1].append(w)
        else:
            rows.append([yc, [w]])
    return [" ".join(w[4] for w in sorted(r[1], key=lambda w: w[0])) for r in rows]


def page_lines(pdf: bytes) -> list[str]:
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    out: list[str] = []
    for page in doc:
        out.extend(rows_from_words(page.get_text("words")))
    return out


def dec(s: str | None) -> Decimal | None:
    if s is None:
        return None
    try:
        return Decimal(s.replace(",", "").replace("%", "").strip())
    except InvalidOperation:
        return None


def norm_sku(s: str) -> str:
    return re.sub(r"[\s-]", "", s.upper())


def _first(lines: list[str], pattern: str) -> re.Match | None:
    rx = re.compile(pattern, re.I)
    for ln in lines:
        m = rx.search(ln)
        if m:
            return m
    return None


def detect_template(lines: list[str]) -> str:
    joined = "\n".join(lines)
    if re.search(r"^PURCHASE ORDER\b", joined, re.M) and "S.No" in joined:
        return "T1"
    if re.search(r"^Item \d+:", joined, re.M):
        return "T2"
    if "ORDER CONFIRMATION" in joined:
        return "T3"
    return "unknown"


def parse_pdf(pdf: bytes) -> ExtractedPO:
    return parse_lines(page_lines(pdf))


def parse_lines(lines: list[str]) -> ExtractedPO:
    tpl = detect_template(lines)
    po = ExtractedPO(template=tpl)
    fc: dict[str, float] = {}

    # ---- header fields
    m = _first(lines, r"^(?:PO No|Purchase Order No\.?|Order Ref)\s*:\s*(\S+)")
    if m:
        po.po_number, fc["po_number"] = m.group(1), 1.0
    else:
        m = _first(lines, r"\b(PO-\d{4,})\b")
        if m:
            po.po_number, fc["po_number"] = m.group(1), 0.6
            po.warnings.append("po_number via fallback")
    m = _first(lines, r"^(?:Supplier|Vendor)\s*:\s*(.+)$")
    if m:
        po.supplier_name, fc["supplier_name"] = m.group(1).strip(), 1.0
    m = _first(lines, r"^(?:Ship To State|Delivery State|Bill-to state code)\s*:\s*([A-Z]{2})\b")
    if m:
        po.buyer_state, fc["buyer_state"] = m.group(1), 1.0

    # ---- tax type
    joined = "\n".join(lines)
    if re.search(r"\bIGST\b", joined) and not re.search(r"CGST\+SGST", joined):
        po.tax_type, fc["tax_type"] = "IGST", 1.0
    elif re.search(r"CGST\+SGST", joined) and not re.search(r"\bIGST\b", joined):
        po.tax_type, fc["tax_type"] = "CGST_SGST", 1.0

    # ---- line items
    n_candidates = sum(1 for ln in lines if re.search(SKU, ln, re.I) and not ln.startswith("Item "))
    items: list[ExLine] = []
    if tpl == "T1":
        rx = re.compile(rf"^(\d+)\s+{SKU}\s+(.*?)\s+(\d+)\s+{NUM}\s+(\d+(?:\.\d+)?)\s+{NUM}$", re.I)
        for ln in lines:
            m = rx.match(ln)
            if m:
                items.append(ExLine(line_no=int(m.group(1)), sku=norm_sku(m.group(2)), qty=int(m.group(4)),
                                    unit_price=dec(m.group(5)), gst_rate=dec(m.group(6)),
                                    tax_amount=dec(m.group(7))))
    elif tpl == "T2":
        cur: dict | None = None
        for ln in lines:
            m = re.match(rf"^Item (\d+):\s*{SKU}", ln, re.I)
            if m:
                cur = dict(line_no=int(m.group(1)), sku=norm_sku(m.group(2)))
                continue
            m = re.match(rf"^Quantity:\s*(\d+)\s+Unit Rate:\s*{NUM}\s+Tax %:\s*(\d+(?:\.\d+)?)\s+Tax:\s*{NUM}$", ln, re.I)
            if m and cur:
                items.append(ExLine(**cur, qty=int(m.group(1)), unit_price=dec(m.group(2)),
                                    gst_rate=dec(m.group(3)), tax_amount=dec(m.group(4))))
                cur = None
        n_candidates = sum(1 for ln in lines if re.match(r"^Item \d+:", ln))
    elif tpl == "T3":
        rx = re.compile(rf"^{SKU}\s+(\d+)\s+{NUM}\s+(\d+(?:\.\d+)?)%\s+{NUM}$", re.I)
        for i, ln in enumerate(lines):
            m = rx.match(ln)
            if m:
                items.append(ExLine(line_no=len(items) + 1, sku=norm_sku(m.group(1)), qty=int(m.group(2)),
                                    unit_price=dec(m.group(3)), gst_rate=dec(m.group(4)),
                                    tax_amount=dec(m.group(5))))
    po.lines = items
    if n_candidates > len(items):
        po.warnings.append(f"{n_candidates - len(items)} candidate line(s) not parsed")
    if items:
        fc["lines"] = len(items) / max(n_candidates, len(items))

    # ---- totals
    def total(patterns: str, key: str):
        m = _first(lines, rf"^(?:{patterns})\s*:?\s*{NUM}\s*$")
        if m:
            setattr(po, key, dec(m.group(1)))
            fc[key] = 1.0
    total(r"Subtotal|Total before tax|Net", "subtotal")
    total(r"Grand Total|Amount payable|Total", "total")
    m = _first(lines, rf"^(?:CGST\+SGST|IGST|Total tax \((?:IGST|CGST\+SGST)\)|GST|Tax Amount)\s*:?\s*{NUM}\s*$")
    if m:
        po.tax, fc["tax"] = dec(m.group(1)), 1.0
    po.field_confidence = fc
    return po
