import asyncio
import uuid

import pytest
import pytest_asyncio

from app import worker
from app.erp import SimulatedERP
from tests.conftest import login
from tests.test_integration import po_body

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def isolate_outbox(pg):
    """Each test starts with no pending messages left over from earlier tests."""
    await pg[0].execute("UPDATE outbox SET status='dead' WHERE status='pending'")


async def new_po(client, world, price="80", validate=True, submit=False):
    num = f"WF-{uuid.uuid4().hex[:8]}"
    r = await client.post("/v1/purchase-orders", headers=world["h"], json=po_body(world["supplier"], num, price=price))
    assert r.status_code == 201, r.text
    po_id = r.json()["id"]
    if validate:
        assert (await client.post(f"/v1/purchase-orders/{po_id}/validate", headers=world["h"])).status_code == 200
    if submit:
        assert (await client.post(f"/v1/purchase-orders/{po_id}/submit", headers=world["h"])).status_code == 200
    return po_id, num


async def state(client, world, po_id):
    return (await client.get(f"/v1/purchase-orders/{po_id}", headers=world["h"])).json()["state"]


async def drain(adapter, **kw):
    out = []
    for _ in range(10):
        r = await worker.process_batch(adapter, base_backoff=0, **kw)
        if not r:
            break
        out += r
    return out


async def test_happy_path_to_completed(client, pg, world):
    adm, _ = pg
    po_id, num = await new_po(client, world, submit=True)
    r = await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])
    assert r.status_code == 200 and r.json()["state"] == "APPROVED"
    assert await adm.fetchval("SELECT count(*) FROM outbox WHERE idempotency_key=$1", f"po:{po_id}:erp.create_po") == 1
    erp = SimulatedERP()
    assert "completed" in await drain(erp)
    assert await state(client, world, po_id) == "COMPLETED"
    assert await adm.fetchval("SELECT count(*) FROM erp_sim_orders WHERE po_number=$1", num) == 1


async def test_four_eyes_requester_cannot_approve_own(client, pg, world):
    num = f"WF-{uuid.uuid4().hex[:8]}"
    r = await client.post("/v1/purchase-orders", headers=world["ha"], json=po_body(world["supplier"], num))
    po_id = r.json()["id"]
    await client.post(f"/v1/purchase-orders/{po_id}/validate", headers=world["ha"])
    assert (await client.post(f"/v1/purchase-orders/{po_id}/submit", headers=world["ha"])).status_code == 200
    r = await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])
    assert r.status_code == 403 and "four-eyes" in r.text
    assert await state(client, world, po_id) == "PENDING_APPROVAL"


async def test_roles_and_illegal_transitions(client, pg, world):
    po_id, _ = await new_po(client, world, validate=False)
    assert (await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])).status_code == 409  # DRAFT
    assert (await client.post(f"/v1/purchase-orders/{po_id}/submit", headers=world["h"])).status_code == 409    # not validated
    await client.post(f"/v1/purchase-orders/{po_id}/validate", headers=world["h"])
    assert (await client.post(f"/v1/purchase-orders/{po_id}/submit", headers=world["hv"])).status_code == 403   # viewer
    await client.post(f"/v1/purchase-orders/{po_id}/submit", headers=world["h"])
    assert (await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["h"])).status_code == 403   # buyer
    assert (await client.get("/v1/approvals/pending", headers=world["h"])).status_code == 403


async def test_override_reason_required_when_validation_failed(client, pg, world):
    po_id, _ = await new_po(client, world, price="110", submit=True)   # above MRP + contract
    r = await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])
    assert r.status_code == 422 and "override reason" in r.text
    pend = (await client.get("/v1/approvals/pending", headers=world["ha"])).json()
    assert any(x["po_id"] == po_id and x["error_count"] == 2 for x in pend)
    r = await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"],
                          json={"reason": "Supplier price increase accepted by category manager"})
    assert r.status_code == 200
    ex = (await client.get(f"/v1/purchase-orders/{po_id}/explain", headers=world["hv"])).json()
    assert "override reason" in ex["why"] and "category manager" in ex["why"]


async def test_reject_creates_no_outbox(client, pg, world):
    adm, _ = pg
    po_id, _ = await new_po(client, world, submit=True)
    r = await client.post(f"/v1/purchase-orders/{po_id}/reject", headers=world["ha"], json={"reason": "no budget"})
    assert r.json()["state"] == "REJECTED"
    assert await adm.fetchval("SELECT count(*) FROM outbox WHERE idempotency_key=$1", f"po:{po_id}:erp.create_po") == 0
    assert (await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])).status_code == 409


async def test_timeout_after_effect_retries_without_duplicate_effect(client, pg, world):
    adm, _ = pg
    po_id, num = await new_po(client, world, submit=True)
    await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])
    erp = SimulatedERP(fail_after=1)       # first call takes effect, then times out (ambiguous)
    res = await drain(erp)
    assert res.count("retry") == 1 and res.count("completed") == 1
    assert await state(client, world, po_id) == "COMPLETED"
    rows = await adm.fetch("SELECT received_count FROM erp_sim_orders WHERE po_number=$1", num)
    assert len(rows) == 1 and rows[0]["received_count"] == 2   # delivered twice, effect once


async def test_dead_letter_after_max_attempts(client, pg, world):
    adm, _ = pg
    po_id, num = await new_po(client, world, submit=True)
    await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])
    erp = SimulatedERP(fail_before=99)
    res = await drain(erp, max_attempts=3)
    assert res == ["retry", "retry", "dead"]
    assert await state(client, world, po_id) == "FAILED"
    assert await adm.fetchval("SELECT status FROM outbox WHERE idempotency_key=$1", f"po:{po_id}:erp.create_po") == "dead"
    assert await adm.fetchval("SELECT count(*) FROM erp_sim_orders WHERE po_number=$1", num) == 0


async def test_many_concurrent_workers_exactly_one_effect_each(client, pg, world):
    adm, _ = pg
    nums = []
    for _ in range(15):
        po_id, num = await new_po(client, world, submit=True)
        await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])
        nums.append((po_id, num))
    erp = SimulatedERP()
    results = await asyncio.gather(*[drain(erp, batch=3) for _ in range(6)])
    assert sum(r.count("completed") for r in results) == 15
    for po_id, num in nums:
        assert await state(client, world, po_id) == "COMPLETED"
        rows = await adm.fetch("SELECT received_count FROM erp_sim_orders WHERE po_number=$1", num)
        assert [r["received_count"] for r in rows] == [1]


async def test_duplicate_delivery_after_lease_expiry_is_harmless(client, pg, world):
    adm, _ = pg
    po_id, num = await new_po(client, world, submit=True)
    await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])
    erp = SimulatedERP()
    msgs = await worker.claim(batch=50, lease=60)
    mine = [m for m in msgs if m.payload["po_id"] == po_id]
    assert len(mine) == 1
    # two workers end up holding the same message (e.g. lease expired while the first was slow)
    out = await asyncio.gather(worker.handle(mine[0], erp), worker.handle(mine[0], erp))
    assert await state(client, world, po_id) == "COMPLETED"
    rows = await adm.fetch("SELECT received_count FROM erp_sim_orders WHERE po_number=$1", num)
    assert len(rows) == 1, out
    # release other messages claimed by this test so later tests see them again
    await adm.execute("UPDATE outbox SET next_attempt_at = now() WHERE status='pending'")


async def test_explain_timeline_and_point_in_time(client, pg, world):
    po_id, _ = await new_po(client, world, submit=True)
    await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"])
    ex = (await client.get(f"/v1/purchase-orders/{po_id}/explain", headers=world["hv"])).json()
    kinds = [t["kind"] for t in ex["timeline"]]
    assert kinds[0] == "state" and "validation" in kinds and "approval_decision" in kinds
    assert ex["why"].startswith("Decision 'approved'")
    first_ts = ex["timeline"][0]["at"]
    early = (await client.get(f"/v1/purchase-orders/{po_id}/explain", params={"as_of": first_ts}, headers=world["hv"])).json()
    assert len(early["timeline"]) < len(ex["timeline"]) and early["why"] == "No approval decision recorded."


async def test_shadow_mode_report(client, pg, world):
    good, _ = await new_po(client, world)                 # clean -> system says approve
    bad, _ = await new_po(client, world, price="110")     # errors -> system says reject
    r1 = await client.post("/v1/shadow/decisions", headers=world["h"], json=dict(po_id=good, human_decision="approve"))
    r2 = await client.post("/v1/shadow/decisions", headers=world["h"],
                           json=dict(po_id=bad, human_decision="approve", note="trusted vendor"))
    assert r1.json()["agrees"] is True and r2.json()["agrees"] is False
    assert (await client.post("/v1/shadow/decisions", headers=world["h"],
                              json=dict(po_id=good, human_decision="reject"))).status_code == 409
    rep = (await client.get("/v1/shadow/report", headers=world["hv"])).json()
    assert rep["n"] >= 2 and rep["over_flagged_by_system"] >= 1
    assert any(d["po_number"] and "PRICE_ABOVE_MRP" in d["codes"] for d in rep["disagreements"])


async def test_cross_tenant_cannot_decide(client, pg, world):
    po_id, _ = await new_po(client, world, submit=True)
    hb = await login(client, "b_buyer")
    assert (await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=hb)).status_code == 403  # buyer role
    assert (await client.post(f"/v1/purchase-orders/{po_id}/cancel", headers=hb)).status_code == 404
