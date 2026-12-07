from tests.conftest import login
from tests.test_integration import po_body


async def test_dashboard_counts_outcomes_and_is_tenant_scoped(client, pg, world):
    h, ha, hv = world["h"], world["ha"], world["hv"]
    before = (await client.get("/v1/dashboard", headers=hv)).json()
    clean = (await client.post("/v1/purchase-orders", headers=h, json=po_body(world["supplier"], "DASH-OK", qty=10))).json()["id"]
    bad = (await client.post("/v1/purchase-orders", headers=h, json=po_body(world["supplier"], "DASH-BAD", price="95", qty=10))).json()["id"]
    for pid in (clean, bad):
        assert (await client.post(f"/v1/purchase-orders/{pid}/validate", headers=h)).status_code == 200
        assert (await client.post(f"/v1/purchase-orders/{pid}/submit", headers=h)).status_code == 200
    assert (await client.post(f"/v1/purchase-orders/{clean}/approve", headers=ha, json={})).status_code == 200
    assert (await client.post(f"/v1/purchase-orders/{bad}/reject", headers=ha, json=dict(reason="price"))).status_code == 200

    d = (await client.get("/v1/dashboard", headers=hv)).json()
    assert d["totals"]["pos"] == before["totals"]["pos"] + 2
    assert d["quality"]["clean"]["approved"] == before["quality"]["clean"]["approved"] + 1
    assert d["quality"]["flagged"]["rejected"] == before["quality"]["flagged"]["rejected"] + 1
    assert d["totals"]["prevented_value"] > before["totals"]["prevented_value"]
    codes = {f["code"] for f in d["findings"]}
    assert "CONTRACT_PRICE_MISMATCH" in codes
    assert sum(w["created"] for w in d["trend"]) >= 2
    assert d["approvals"]["decided"] >= 2

    # another tenant sees none of it
    other = (await client.get("/v1/dashboard", headers=await login(client, "b_buyer"))).json()
    assert other["totals"]["pos"] == 0 and other["findings"] == [] and other["suppliers"] == []


async def test_dashboard_requires_auth(client, pg):
    assert (await client.get("/v1/dashboard")).status_code == 401
