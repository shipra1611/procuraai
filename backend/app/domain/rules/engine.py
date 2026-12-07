"""Deterministic purchase-order validation.

No LLM is involved. Every finding is reproducible from the inputs, which is
what lets the AI layer *explain* results without being able to change them.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Callable

from .models import (Finding, MasterData, PurchaseOrder, Severity,
                     ValidationResult)

CENT = Decimal("0.01")
TOLERANCE = Decimal("0.01")  # absolute, covers per-line rounding


def money(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def line_taxable(qty: int, unit_price: Decimal) -> Decimal:
    return money(Decimal(qty) * unit_price)


def line_tax(taxable: Decimal, rate: Decimal) -> Decimal:
    return money(taxable * rate / Decimal(100))


def _close(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= TOLERANCE


Rule = Callable[[PurchaseOrder, MasterData], list[Finding]]


def check_references(po: PurchaseOrder, md: MasterData) -> list[Finding]:
    out: list[Finding] = []
    if po.supplier_id not in md.suppliers:
        out.append(Finding(code="UNKNOWN_SUPPLIER", severity=Severity.ERROR,
                           message=f"Supplier {po.supplier_id} not in master data"))
    for ln in po.lines:
        if ln.sku not in md.products:
            out.append(Finding(code="UNKNOWN_PRODUCT", severity=Severity.ERROR,
                               line_no=ln.line_no, message=f"SKU {ln.sku} not in product master"))
    return out


def check_mrp(po: PurchaseOrder, md: MasterData) -> list[Finding]:
    out = []
    for ln in po.lines:
        p = md.products.get(ln.sku)
        if p and ln.unit_price > p.mrp + TOLERANCE:
            out.append(Finding(code="PRICE_ABOVE_MRP", severity=Severity.ERROR, line_no=ln.line_no,
                               message="Unit price exceeds MRP",
                               expected=f"<= {p.mrp}", actual=str(ln.unit_price)))
    return out


def check_contract_price(po: PurchaseOrder, md: MasterData) -> list[Finding]:
    prices = {(c.supplier_id, c.sku): c.price for c in md.contract_prices}
    out = []
    for ln in po.lines:
        agreed = prices.get((po.supplier_id, ln.sku))
        if agreed is None:
            if ln.sku in md.products:
                out.append(Finding(code="UNCONTRACTED_ITEM", severity=Severity.WARNING,
                                   line_no=ln.line_no,
                                   message="No contract price for this supplier/SKU"))
        elif not _close(ln.unit_price, agreed):
            out.append(Finding(code="CONTRACT_PRICE_MISMATCH", severity=Severity.ERROR,
                               line_no=ln.line_no, message="Unit price differs from contract price",
                               expected=str(agreed), actual=str(ln.unit_price)))
    return out


def check_moq(po: PurchaseOrder, md: MasterData) -> list[Finding]:
    out = []
    for ln in po.lines:
        p = md.products.get(ln.sku)
        if p and ln.qty < p.moq:
            out.append(Finding(code="MOQ_VIOLATION", severity=Severity.ERROR, line_no=ln.line_no,
                               message="Quantity below minimum order quantity",
                               expected=f">= {p.moq}", actual=str(ln.qty)))
    return out


def check_mov(po: PurchaseOrder, md: MasterData) -> list[Finding]:
    sup = md.suppliers.get(po.supplier_id)
    if not sup:
        return []
    subtotal = sum((line_taxable(l.qty, l.unit_price) for l in po.lines), Decimal(0))
    if subtotal < sup.mov:
        return [Finding(code="MOV_VIOLATION", severity=Severity.ERROR,
                        message="Order value below supplier minimum order value",
                        expected=f">= {sup.mov}", actual=str(subtotal))]
    return []


def check_gst(po: PurchaseOrder, md: MasterData) -> list[Finding]:
    out = []
    for ln in po.lines:
        p = md.products.get(ln.sku)
        if p and ln.gst_rate != p.gst_rate:
            out.append(Finding(code="GST_RATE_MISMATCH", severity=Severity.ERROR, line_no=ln.line_no,
                               message="GST rate differs from product master",
                               expected=f"{p.gst_rate}%", actual=f"{ln.gst_rate}%"))
        expected_tax = line_tax(line_taxable(ln.qty, ln.unit_price), ln.gst_rate)
        if not _close(ln.tax_amount, expected_tax):
            out.append(Finding(code="GST_AMOUNT_MISMATCH", severity=Severity.ERROR,
                               line_no=ln.line_no, message="Stated tax does not equal taxable value x rate",
                               expected=str(expected_tax), actual=str(ln.tax_amount)))
    sup = md.suppliers.get(po.supplier_id)
    if sup:
        # Same state => CGST+SGST, different state => IGST.
        expected_type = "CGST_SGST" if sup.state == po.buyer_state else "IGST"
        if po.tax_type != expected_type:
            out.append(Finding(code="TAX_TYPE_MISMATCH", severity=Severity.ERROR,
                               message="Tax type inconsistent with place of supply",
                               expected=expected_type, actual=po.tax_type))
    return out


def check_totals(po: PurchaseOrder, md: MasterData) -> list[Finding]:
    sub = sum((line_taxable(l.qty, l.unit_price) for l in po.lines), Decimal(0))
    tax = sum((l.tax_amount for l in po.lines), Decimal(0))
    out = []
    if not _close(po.stated_subtotal, sub) or not _close(po.stated_tax, tax) \
            or not _close(po.stated_total, po.stated_subtotal + po.stated_tax):
        out.append(Finding(code="TOTAL_MISMATCH", severity=Severity.ERROR,
                           message="Header totals do not reconcile with lines",
                           expected=f"subtotal={sub} tax={tax} total={sub + tax}",
                           actual=f"subtotal={po.stated_subtotal} tax={po.stated_tax} total={po.stated_total}"))
    return out


RULES: list[Rule] = [check_references, check_mrp, check_contract_price, check_moq,
                     check_mov, check_gst, check_totals]


def validate_po(po: PurchaseOrder, md: MasterData) -> ValidationResult:
    findings: list[Finding] = []
    for rule in RULES:
        findings.extend(rule(po, md))
    return ValidationResult(po_number=po.po_number, findings=findings)
