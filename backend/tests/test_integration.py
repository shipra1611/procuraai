import asyncio
import time
import uuid
from decimal import Decimal

import jwt
import pytest

from tests.conftest import ORG_A, ORG_B, login

pytestmark = pytest.mark.asyncio


def po_body(supplier_id, number, price="80", rate="18", qty=10, state="KA", tax_type="CGST_SGST"):
    taxable = Decimal(price) * qty
    tax = (taxable * Decimal(rate) / 100).quantize(Decimal("0.01"))
    return dict(po_number=number, supplier_id=supplier_id, buyer_state=state, tax_type=tax_type,
                lines=[dict(line_no=1, sku="A", qty=qty, unit_price=price, gst_rate=rate, tax_amount=str(tax))],
                stated_subtotal=str(taxable), stated_tax=str(tax), stated_total=str(taxable + tax))


async def test_login_failures_are_generic(client, pg):
    for body in (
        dict(email="a_buyer@x.com", password="wrong", org_id=str(ORG_A)),
        dict(email="nobody@x.com", password="x", org_id=str(ORG_A)),
        dict(email="a_buyer@x.com", password="pw-a_buyer", org_id=str(ORG_B)),  # not a member
    ):
        r = await client.post("/v1/auth/login", json=body)
        assert r.status_code == 401 and r.json() == {"detail": "invalid credentials"}


async def test_token_tampering_rejected(client, pg, world):
    assert (await client.get("/v1/suppliers")).status_code == 401
    forged = jwt.encode({"sub": str(uuid.uuid4()), "org": str(ORG_A), "role": "admin",
                         "exp": int(time.time()) + 600}, "y" * 48, algorithm="HS256")
    assert (await client.get("/v1/suppliers", headers={"Authorization": f"Bearer {forged}"})).status_code == 401
    expired = jwt.encode({"sub": str(uuid.uuid4()), "org": str(ORG_A), "role": "viewer",
                          "exp": int(time.time()) - 5}, "x" * 48, algorithm="HS256")
    assert (await client.get("/v1/suppliers", headers={"Authorization": f"Bearer {expired}"})).status_code == 401
    none_alg = jwt.encode({"sub": str(uuid.uuid4()), "org": str(ORG_A), "role": "admin",
                           "exp": int(time.time()) + 600}, None, algorithm="none")
    assert (await client.get("/v1/suppliers", headers={"Authorization": f"Bearer {none_alg}"})).status_code == 401


async def test_rbac(client, pg, world):
    hv = await login(client, "a_viewer")
    assert (await client.get("/v1/suppliers", headers=hv)).status_code == 200
    assert (await client.post("/v1/suppliers", headers=hv,
                              json=dict(name="X", state="KA", mov="1"))).status_code == 403
    # buyer may not change contract prices; approver may
    r = await client.put(f"/v1/suppliers/{world['supplier']}/contract-prices", headers=world["h"],
                         json=dict(sku="A", price="1"))
    assert r.status_code == 403


async def test_cross_tenant_isolation(client, pg, world):
    hb = await login(client, "b_buyer")
    assert (await client.get("/v1/suppliers", headers=hb)).json() == []
    assert (await client.get("/v1/products", headers=hb)).json() == []
    # B cannot reference A's supplier
    r = await client.post("/v1/purchase-orders", headers=hb, json=po_body(world["supplier"], "B-1"))
    assert r.status_code == 404
    # B cannot read A's PO
    ok = await client.post("/v1/purchase-orders", headers=world["h"], json=po_body(world["supplier"], "ISO-1"))
    assert ok.status_code == 201
    assert (await client.get(f"/v1/purchase-orders/{ok.json()['id']}", headers=hb)).status_code == 404
    assert (await client.post(f"/v1/purchase-orders/{ok.json()['id']}/validate", headers=hb)).status_code == 404
    # same sku / po_number are independent per tenant
    await client.post("/v1/products", headers=hb, json=dict(sku="A", name="B's A", mrp="5", gst_rate="5"))


async def test_clean_po_validates_and_moves_to_validated(client, pg, world):
    r = await client.post("/v1/purchase-orders", headers=world["h"], json=po_body(world["supplier"], "CLEAN-1"))
    po_id = r.json()["id"]
    assert r.json()["state"] == "DRAFT"
    v = await client.post(f"/v1/purchase-orders/{po_id}/validate", headers=world["h"])
    assert v.status_code == 200
    j = v.json()
    assert j["state"] == "VALIDATED" and j["latest_validation"]["passed"] is True
    assert j["latest_validation"]["findings"] == []


async def test_defective_po_findings_and_audit(client, pg, world):
    adm, _ = pg
    body = po_body(world["supplier"], "BAD-1", price="110")  # above MRP and contract
    po_id = (await client.post("/v1/purchase-orders", headers=world["h"], json=body)).json()["id"]
    j = (await client.post(f"/v1/purchase-orders/{po_id}/validate", headers=world["h"])).json()
    codes = {f["code"] for f in j["latest_validation"]["findings"]}
    assert codes == {"PRICE_ABOVE_MRP", "CONTRACT_PRICE_MISMATCH"}
    assert j["latest_validation"]["passed"] is False
    # evidence trail: workflow events + audit rows written
    ev = await adm.fetch("SELECT from_state,to_state FROM workflow_events e JOIN workflows w "
                         "ON w.id=e.workflow_id WHERE w.subject_id=$1 ORDER BY e.id", uuid.UUID(po_id))
    assert [(r["from_state"], r["to_state"]) for r in ev] == [(None, "DRAFT"), ("DRAFT", "VALIDATED")]
    n = await adm.fetchval("SELECT count(*) FROM audit_logs WHERE resource=$1", f"po:{po_id}")
    assert n >= 2  # po.create + po.validate


async def test_duplicate_po_number_conflict(client, pg, world):
    b = po_body(world["supplier"], "DUP-1")
    assert (await client.post("/v1/purchase-orders", headers=world["h"], json=b)).status_code == 201
    assert (await client.post("/v1/purchase-orders", headers=world["h"], json=b)).status_code == 409


async def test_unknown_sku_rejected(client, pg, world):
    b = po_body(world["supplier"], "UNK-1")
    b["lines"][0]["sku"] = "NOPE"
    assert (await client.post("/v1/purchase-orders", headers=world["h"], json=b)).status_code == 422


async def test_concurrent_validation_is_serialised(client, pg, world):
    adm, _ = pg
    po_id = (await client.post("/v1/purchase-orders", headers=world["h"],
                               json=po_body(world["supplier"], "CONC-1"))).json()["id"]
    rs = await asyncio.gather(*[client.post(f"/v1/purchase-orders/{po_id}/validate", headers=world["h"])
                                for _ in range(20)])
    assert [r.status_code for r in rs] == [200] * 20
    n_val = await adm.fetchval(
        "SELECT count(*) FROM workflow_events e JOIN workflows w ON w.id=e.workflow_id "
        "WHERE w.subject_id=$1 AND e.to_state='VALIDATED'", uuid.UUID(po_id))
    assert n_val == 1, "exactly one DRAFT->VALIDATED transition under 20 concurrent validations"
    assert await adm.fetchval("SELECT count(*) FROM validation_runs WHERE po_id=$1", uuid.UUID(po_id)) == 20
