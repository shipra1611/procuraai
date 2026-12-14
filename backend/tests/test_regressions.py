import pytest

from app.agent.graph import run_agent
from app.ai.llm import ToolCall
from app.tools.registry import ToolError, call_tool
from tests.test_agent_mcp import principal, script
from tests.test_integration import po_body
from tests.test_workflow import new_po, state, isolate_outbox  # noqa: F401

pytestmark = pytest.mark.asyncio


async def test_read_only_agent_cannot_validate(client, pg, world):
    po_id, _ = await new_po(client, world, validate=False)
    buyer = await principal(pg, "a_buyer")
    r = await run_agent(script([ToolCall("validate_purchase_order", {"po_id": po_id})], "ok"), buyer, "check it")
    assert r.tool_log[0]["error"] and await state(client, world, po_id) == "DRAFT"


async def test_decided_po_cannot_be_revalidated(client, pg, world):
    po_id, _ = await new_po(client, world, price="90", submit=True)
    r = await client.post(f"/v1/purchase-orders/{po_id}/approve", headers=world["ha"], json={"reason": "urgent"})
    assert r.status_code == 200, r.text
    r = await client.post(f"/v1/purchase-orders/{po_id}/validate", headers=world["h"])
    assert r.status_code == 409
    why = (await client.get(f"/v1/purchase-orders/{po_id}/explain", headers=world["h"])).json()["why"]
    assert "override reason: 'urgent'" in why


async def test_newest_contract_price_wins_on_the_same_day(client, pg, world):
    sup = (await client.post("/v1/suppliers", headers=world["h"],
                             json=dict(name="Same Day Traders", state="KA", mov="0"))).json()["id"]
    for price in ("80", "70"):
        body = f"1. PRICING\nSKU9001 (W): INR {price}.00 per unit\n"
        await client.post("/v1/products", headers=world["h"],
                          json=dict(sku="SKU9001", name="W", mrp="100", gst_rate="18", moq=1))
        r = await client.post("/v1/contracts", headers=world["h"], data={"supplier_id": sup},
                              files={"file": (f"c{price}.txt", body.encode(), "text/plain")})
        assert r.status_code == 201, r.text
        r = await client.post(f"/v1/contract-proposals/{r.json()['proposal_id']}/approve", headers=world["ha"])
        assert r.status_code == 200, r.text
    body = po_body(sup, "SAME-DAY-1", price="70")
    body["lines"][0]["sku"] = "SKU9001"
    po_id = (await client.post("/v1/purchase-orders", headers=world["h"], json=body)).json()["id"]
    v = (await client.post(f"/v1/purchase-orders/{po_id}/validate", headers=world["h"])).json()["latest_validation"]
    assert v["passed"], v["findings"]


async def test_state_filter_written_in_words_still_finds_orders(client, pg, world):
    po_id, num = await new_po(client, world, submit=True)
    viewer = await principal(pg, "a_viewer")
    r = await call_tool("list_purchase_orders", {"state": "Pending Approval", "limit": 100}, viewer)
    assert num in [o["po_number"] for o in r]


async def test_unknown_state_filter_is_an_error_not_an_empty_list(client, pg, world):
    viewer = await principal(pg, "a_viewer")
    with pytest.raises(ToolError, match="PENDING_APPROVAL"):
        await call_tool("list_purchase_orders", {"state": "awaiting sign-off"}, viewer)


async def test_order_list_shows_validation_results_and_supplier_names(client, pg, world):
    po_id, num = await new_po(client, world, price="110", submit=True)
    viewer = await principal(pg, "a_viewer")
    rows = await call_tool("list_purchase_orders", {"limit": 100}, viewer)
    row = next(r for r in rows if r["po_number"] == num)
    assert row["validation"] == "failed" and "PRICE_ABOVE_MRP" in row["errors"] and row["supplier"]
    api = (await client.get("/v1/purchase-orders", params={"limit": 100}, headers=world["hv"])).json()
    assert next(r for r in api if r["po_number"] == num)["latest_validation"]["passed"] is False


async def test_tools_accept_po_numbers_within_the_tenant_only(client, pg, world):
    po_id, num = await new_po(client, world)
    viewer = await principal(pg, "a_viewer")
    r = await call_tool("get_purchase_order", {"po_id": num}, viewer)
    assert r["id"] == po_id and r["supplier"]
    with pytest.raises(ToolError, match="404"):
        await call_tool("get_purchase_order", {"po_id": num}, await principal(pg, "b_buyer"))


async def test_buyer_can_submit_a_flagged_order_by_number(client, pg, world):
    po_id, num = await new_po(client, world, price="110")
    buyer = await principal(pg, "a_buyer")
    r = await call_tool("request_approval", {"po_id": num}, buyer, allow_writes=True)
    assert r["state"] == "PENDING_APPROVAL" and r["latest_validation"]["passed"] is False


async def test_scorecard_counts_are_explicit(client, pg, world):
    await new_po(client, world, price="110")
    viewer = await principal(pg, "a_viewer")
    sid = (await call_tool("list_purchase_orders", {"limit": 1}, viewer))[0]["supplier_id"]
    s = await call_tool("get_supplier_scorecard", {"supplier_id": sid}, viewer)
    assert s["validated_orders"] == s["validated_orders_without_errors"] + s["validated_orders_with_errors"]
    assert s["validated_orders_with_errors"] >= 1


async def test_contract_search_never_lends_one_suppliers_terms_to_another(client, pg, world):
    sup = (await client.post("/v1/suppliers", headers=world["h"],
                             json=dict(name="Palar Castings", state="KA", mov="0"))).json()["id"]
    body = "1. PAYMENT TERMS\nThe Buyer shall pay each invoice within 41 days of receipt.\n"
    r = await client.post("/v1/contracts", headers=world["h"], data={"supplier_id": sup},
                          files={"file": ("palar.txt", body.encode(), "text/plain")})
    assert r.status_code == 201, r.text
    viewer = await principal(pg, "a_viewer")
    q = dict(query="payment terms")
    unknown = await call_tool("search_contracts", dict(q, supplier_name="Sahara Polymers"), viewer)
    assert unknown["passages"] == [] and "Sahara Polymers" in unknown["note"]
    known = await call_tool("search_contracts", dict(q, supplier_name="Palar Castings"), viewer)
    assert known["passages"] and {p["supplier"] for p in known["passages"]} == {"Palar Castings"}
    open_search = await call_tool("search_contracts", q, viewer)
    assert all(p["supplier"] for p in open_search["passages"])
