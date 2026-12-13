from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.auth import Principal, issue_token, require, verify_password
from app.db import tenant_tx
from app.domain.rules.engine import validate_po
from app.domain.rules.models import (ContractPrice, Finding, MasterData, POLine, Product,
                                     PurchaseOrder, Supplier)
from app.workflow import service as wf
from app.workflow.state_machine import State

router = APIRouter(prefix="/v1")


# ---------- auth ----------
class LoginIn(BaseModel):
    email: str
    password: str
    org_id: UUID


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


@router.post("/auth/login", response_model=TokenOut)
async def login(body: LoginIn) -> TokenOut:
    async with tenant_tx(None) as conn:
        u = (await conn.execute(text("SELECT id, password_hash FROM users WHERE email = :e"),
                                {"e": body.email.lower()})).first()
    pw_ok = verify_password(body.password, u.password_hash if u else None)
    role = None
    if u and pw_ok:
        async with tenant_tx(body.org_id) as conn:
            role = (await conn.execute(text(
                "SELECT role FROM memberships WHERE user_id = :u"), {"u": u.id})).scalar()
    if not (u and pw_ok and role):
        # one generic error for: unknown user, wrong password, not a member of that org
        raise HTTPException(401, "invalid credentials")
    return TokenOut(access_token=issue_token(u.id, body.org_id, role))


# ---------- master data ----------
class SupplierIn(BaseModel):
    name: str = Field(min_length=1)
    state: str = Field(min_length=2, max_length=3)
    mov: Decimal = Field(ge=0)


class SupplierOut(SupplierIn):
    id: UUID


class ProductIn(BaseModel):
    sku: str = Field(min_length=1)
    name: str
    hsn: str | None = None
    mrp: Decimal = Field(ge=0)
    gst_rate: Decimal = Field(ge=0, le=100)
    moq: int = Field(default=1, ge=1)


class ProductOut(ProductIn):
    id: UUID


@router.post("/suppliers", response_model=SupplierOut, status_code=201)
async def create_supplier(b: SupplierIn, p: Principal = Depends(require("buyer"))):
    async with tenant_tx(p.org_id) as conn:
        try:
            r = (await conn.execute(text(
                "INSERT INTO suppliers(org_id,name,state,mov) VALUES (CAST(:o AS uuid),:n,:s,:m) "
                "RETURNING id"), {"o": str(p.org_id), "n": b.name, "s": b.state, "m": b.mov})).scalar_one()
        except IntegrityError:
            raise HTTPException(409, "supplier already exists")
        await wf.audit(conn, p.org_id, p.user_id, "user", "supplier.create", f"supplier:{r}")
    return SupplierOut(id=r, **b.model_dump())


@router.get("/suppliers", response_model=list[SupplierOut])
async def list_suppliers(p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        rows = (await conn.execute(text("SELECT id,name,state,mov FROM suppliers ORDER BY name"))).all()
    return [SupplierOut(id=r.id, name=r.name, state=r.state, mov=r.mov) for r in rows]


@router.post("/products", response_model=ProductOut, status_code=201)
async def create_product(b: ProductIn, p: Principal = Depends(require("buyer"))):
    async with tenant_tx(p.org_id) as conn:
        try:
            r = (await conn.execute(text(
                "INSERT INTO products(org_id,sku,name,hsn,mrp,gst_rate,moq) "
                "VALUES (CAST(:o AS uuid),:sku,:n,:h,:mrp,:g,:moq) RETURNING id"),
                {"o": str(p.org_id), "sku": b.sku, "n": b.name, "h": b.hsn, "mrp": b.mrp,
                 "g": b.gst_rate, "moq": b.moq})).scalar_one()
        except IntegrityError:
            raise HTTPException(409, "sku already exists")
        await wf.audit(conn, p.org_id, p.user_id, "user", "product.create", f"product:{r}")
    return ProductOut(id=r, **b.model_dump())


@router.get("/products", response_model=list[ProductOut])
async def list_products(p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        rows = (await conn.execute(text(
            "SELECT id,sku,name,hsn,mrp,gst_rate,moq FROM products ORDER BY sku"))).all()
    return [ProductOut(**r._mapping) for r in rows]


class ContractPriceIn(BaseModel):
    sku: str
    price: Decimal = Field(ge=0)


@router.put("/suppliers/{supplier_id}/contract-prices", status_code=204)
async def set_contract_price(supplier_id: UUID, b: ContractPriceIn,
                             p: Principal = Depends(require("approver"))):
    async with tenant_tx(p.org_id) as conn:
        sup = (await conn.execute(text("SELECT 1 FROM suppliers WHERE id=:i"), {"i": supplier_id})).first()
        prod = (await conn.execute(text("SELECT id FROM products WHERE sku=:s"), {"s": b.sku})).first()
        if not sup or not prod:
            raise HTTPException(404, "supplier or sku not found")
        cid = (await conn.execute(text(
            "SELECT id FROM contracts WHERE supplier_id=:s ORDER BY effective_from DESC, created_at DESC LIMIT 1"),
            {"s": supplier_id})).scalar()
        if cid is None:
            cid = (await conn.execute(text(
                "INSERT INTO contracts(org_id,supplier_id,effective_from) "
                "VALUES (CAST(:o AS uuid),:s,:d) RETURNING id"),
                {"o": str(p.org_id), "s": supplier_id, "d": date.today()})).scalar_one()
        await conn.execute(text(
            "INSERT INTO contract_prices(org_id,contract_id,product_id,price) "
            "VALUES (CAST(:o AS uuid),:c,:p,:price) "
            "ON CONFLICT (contract_id,product_id) DO UPDATE SET price = EXCLUDED.price"),
            {"o": str(p.org_id), "c": cid, "p": prod.id, "price": b.price})
        await wf.audit(conn, p.org_id, p.user_id, "user", "contract_price.set",
                       f"supplier:{supplier_id}", {"sku": b.sku, "price": str(b.price)})


# ---------- purchase orders ----------
class POIn(BaseModel):
    po_number: str = Field(min_length=1)
    supplier_id: UUID
    buyer_state: str
    tax_type: str = Field(pattern="^(CGST_SGST|IGST)$")
    lines: list[POLine] = Field(min_length=1)
    stated_subtotal: Decimal
    stated_tax: Decimal
    stated_total: Decimal


class ValidationOut(BaseModel):
    passed: bool
    findings: list[Finding]


class POOut(BaseModel):
    id: UUID
    po_number: str
    supplier_id: UUID
    state: str
    stated_total: Decimal
    latest_validation: ValidationOut | None = None


async def create_po_tx(conn, p: Principal, b: POIn) -> UUID:
    if not (await conn.execute(text("SELECT 1 FROM suppliers WHERE id=:i"), {"i": b.supplier_id})).first():
        raise HTTPException(404, "supplier not found")
    skus = {l.sku for l in b.lines}
    pmap = {r.sku: r.id for r in (await conn.execute(
        text("SELECT id, sku FROM products WHERE sku = ANY(:s)"), {"s": list(skus)})).all()}
    missing = skus - set(pmap)
    if missing:
        raise HTTPException(422, f"unknown SKUs: {sorted(missing)}")
    try:
        async with conn.begin_nested():
            po_id = (await conn.execute(text(
                "INSERT INTO purchase_orders(org_id,po_number,supplier_id,buyer_state,tax_type,"
                "subtotal,tax_total,total,created_by) VALUES (CAST(:o AS uuid),:n,:s,:bs,:tt,:st,:tx,:t,:u) "
                "RETURNING id"),
                {"o": str(p.org_id), "n": b.po_number, "s": b.supplier_id, "bs": b.buyer_state,
                 "tt": b.tax_type, "st": b.stated_subtotal, "tx": b.stated_tax,
                 "t": b.stated_total, "u": p.user_id})).scalar_one()
    except IntegrityError:
        raise HTTPException(409, "po_number already exists")
    for l in b.lines:
        await conn.execute(text(
            "INSERT INTO po_items(org_id,po_id,line_no,product_id,qty,unit_price,gst_rate,tax_amount) "
            "VALUES (CAST(:o AS uuid),:po,:ln,:pr,:q,:up,:g,:ta)"),
            {"o": str(p.org_id), "po": po_id, "ln": l.line_no, "pr": pmap[l.sku], "q": l.qty,
             "up": l.unit_price, "g": l.gst_rate, "ta": l.tax_amount})
    await wf.create_workflow(conn, p.org_id, "purchase_order", po_id, p.user_id)
    await wf.audit(conn, p.org_id, p.user_id, "user", "po.create", f"po:{po_id}")
    return po_id


@router.post("/purchase-orders", response_model=POOut, status_code=201)
async def create_po(b: POIn, p: Principal = Depends(require("buyer"))):
    async with tenant_tx(p.org_id) as conn:
        po_id = await create_po_tx(conn, p, b)
    return POOut(id=po_id, po_number=b.po_number, supplier_id=b.supplier_id,
                 state=State.DRAFT.value, stated_total=b.stated_total)


async def _load_po(conn, po_id: UUID):
    h = (await conn.execute(text(
        "SELECT po.*, w.state FROM purchase_orders po JOIN workflows w "
        "ON w.subject_id = po.id AND w.org_id = po.org_id WHERE po.id = :i"), {"i": po_id})).first()
    if not h:
        raise HTTPException(404, "purchase order not found")
    return h


@router.get("/purchase-orders/{po_id}", response_model=POOut)
async def get_po(po_id: UUID, p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        h = await _load_po(conn, po_id)
        v = (await conn.execute(text(
            "SELECT passed, findings FROM validation_runs WHERE po_id=:i "
            "ORDER BY created_at DESC, id LIMIT 1"), {"i": po_id})).first()
    return POOut(id=h.id, po_number=h.po_number, supplier_id=h.supplier_id, state=h.state,
                 stated_total=h.total,
                 latest_validation=ValidationOut(passed=v.passed, findings=v.findings) if v else None)


@router.post("/purchase-orders/{po_id}/validate", response_model=POOut)
async def validate(po_id: UUID, p: Principal = Depends(require("buyer"))):
    async with tenant_tx(p.org_id) as conn:
        h = await _load_po(conn, po_id)
        # serialise concurrent validations of the same PO
        state = State((await conn.execute(text(
            "SELECT state FROM workflows WHERE subject_id=:i FOR UPDATE"), {"i": po_id})).scalar_one())
        if state not in (State.DRAFT, State.VALIDATED, State.PENDING_APPROVAL):
            raise HTTPException(409, f"PO is already decided or closed (is {state.value}); it cannot be re-validated")
        items = (await conn.execute(text(
            "SELECT i.line_no, pr.sku, i.qty, i.unit_price, i.gst_rate, i.tax_amount "
            "FROM po_items i JOIN products pr ON pr.id = i.product_id AND pr.org_id = i.org_id "
            "WHERE i.po_id=:i ORDER BY i.line_no"), {"i": po_id})).all()
        sup = (await conn.execute(text("SELECT id,name,state,mov FROM suppliers WHERE id=:i"),
                                  {"i": h.supplier_id})).one()
        prods = (await conn.execute(text(
            "SELECT sku,name,mrp,gst_rate,moq FROM products WHERE sku = ANY(:s)"),
            {"s": [r.sku for r in items]})).all()
        cps = (await conn.execute(text(
            "SELECT DISTINCT ON (pr.sku) pr.sku, cp.price FROM contract_prices cp "
            "JOIN contracts c ON c.id = cp.contract_id AND c.org_id = cp.org_id "
            "JOIN products pr ON pr.id = cp.product_id AND pr.org_id = cp.org_id "
            "WHERE c.supplier_id = :s AND c.effective_from <= CURRENT_DATE "
            "AND (c.effective_to IS NULL OR c.effective_to >= CURRENT_DATE) "
            "ORDER BY pr.sku, c.effective_from DESC, c.created_at DESC"), {"s": h.supplier_id})).all()
        md = MasterData(
            products={r.sku: Product(sku=r.sku, name=r.name, mrp=r.mrp, gst_rate=r.gst_rate, moq=r.moq)
                      for r in prods},
            suppliers={str(sup.id): Supplier(id=str(sup.id), name=sup.name, state=sup.state, mov=sup.mov)},
            contract_prices=[ContractPrice(supplier_id=str(sup.id), sku=r.sku, price=r.price) for r in cps])
        po = PurchaseOrder(
            po_number=h.po_number, supplier_id=str(h.supplier_id), buyer_state=h.buyer_state,
            tax_type=h.tax_type, stated_subtotal=h.subtotal, stated_tax=h.tax_total,
            stated_total=h.total,
            lines=[POLine(line_no=r.line_no, sku=r.sku, qty=r.qty, unit_price=r.unit_price,
                          gst_rate=r.gst_rate, tax_amount=r.tax_amount) for r in items])
        res = validate_po(po, md)
        findings_json = json.dumps([f.model_dump(mode="json") for f in res.findings])
        await conn.execute(text(
            "INSERT INTO validation_runs(org_id,po_id,passed,findings,created_by) "
            "VALUES (CAST(:o AS uuid),:po,:ps,CAST(:f AS jsonb),:u)"),
            {"o": str(p.org_id), "po": po_id, "ps": res.passed, "f": findings_json, "u": p.user_id})
        await wf.audit(conn, p.org_id, p.user_id, "user", "po.validate", f"po:{po_id}",
                       {"passed": res.passed, "codes": sorted(res.codes)})
        if state == State.DRAFT:
            state = await wf.transition(conn, p.org_id, po_id, State.VALIDATED, p.user_id,
                                        {"passed": res.passed})
    return POOut(id=h.id, po_number=h.po_number, supplier_id=h.supplier_id, state=state.value,
                 stated_total=h.total,
                 latest_validation=ValidationOut(passed=res.passed, findings=res.findings))
