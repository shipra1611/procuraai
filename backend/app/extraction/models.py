from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field


class ExLine(BaseModel):
    line_no: int
    sku: str | None = None
    qty: int | None = None
    unit_price: Decimal | None = None
    gst_rate: Decimal | None = None
    tax_amount: Decimal | None = None


class ExtractedPO(BaseModel):
    po_number: str | None = None
    supplier_name: str | None = None
    buyer_state: str | None = None
    tax_type: str | None = Field(default=None, pattern="^(CGST_SGST|IGST)$")
    lines: list[ExLine] = []
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    template: str = "unknown"
    warnings: list[str] = []
    field_confidence: dict[str, float] = {}


class ExtractionResult(BaseModel):
    po: ExtractedPO
    confidence: float
    route: str  # auto | review | reject
    extractor: str
