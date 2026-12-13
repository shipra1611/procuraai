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
