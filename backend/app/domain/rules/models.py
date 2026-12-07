"""Typed inputs/outputs for deterministic PO validation.

Money is always Decimal, never float. Rates are percentages (18 == 18%).
"""
from __future__ import annotations

from decimal import Decimal
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class Severity(str, Enum):
    ERROR = "error"      # blocks auto-approval
    WARNING = "warning"  # needs reviewer attention


class Product(BaseModel):
    sku: str
    name: str = ""
    mrp: Decimal
    gst_rate: Decimal
    moq: int = 1


class Supplier(BaseModel):
    id: str
    name: str = ""
    state: str
    mov: Decimal = Decimal("0")


class ContractPrice(BaseModel):
    supplier_id: str
    sku: str
    price: Decimal


class POLine(BaseModel):
    line_no: int
    sku: str
    qty: int = Field(gt=0)
    unit_price: Decimal
    gst_rate: Decimal
    tax_amount: Decimal  # as stated on the document


class PurchaseOrder(BaseModel):
    po_number: str
    supplier_id: str
    buyer_state: str
    tax_type: Literal["CGST_SGST", "IGST"]  # as stated on the document
    lines: list[POLine]
    stated_subtotal: Decimal
    stated_tax: Decimal
    stated_total: Decimal


class MasterData(BaseModel):
    """Everything the engine may consult. Built per tenant by the caller."""
    products: dict[str, Product]
    suppliers: dict[str, Supplier]
    contract_prices: list[ContractPrice] = []


class Finding(BaseModel):
    code: str
    severity: Severity
    message: str
    line_no: int | None = None
    expected: str | None = None
    actual: str | None = None


class ValidationResult(BaseModel):
    po_number: str
    findings: list[Finding]

    @property
    def passed(self) -> bool:
        return not any(f.severity == Severity.ERROR for f in self.findings)

    @property
    def codes(self) -> set[str]:
        return {f.code for f in self.findings}
