from fastapi.testclient import TestClient

from app.main import app

c = TestClient(app)


def test_health():
    assert c.get("/health").json() == {"status": "ok"}


def test_validate_endpoint_roundtrip():
    payload = dict(
        po=dict(po_number="P1", supplier_id="S", buyer_state="KA", tax_type="IGST",
                lines=[dict(line_no=1, sku="A", qty=10, unit_price="80", gst_rate="18", tax_amount="144.00")],
                stated_subtotal="800.00", stated_tax="144.00", stated_total="944.00"),
        master=dict(products={"A": dict(sku="A", mrp="100", gst_rate="18", moq=10)},
                    suppliers={"S": dict(id="S", state="KA", mov="500")},
                    contract_prices=[dict(supplier_id="S", sku="A", price="80")]))
    r = c.post("/v1/po/validate", json=payload).json()
    assert [f["code"] for f in r["findings"]] == ["TAX_TYPE_MISMATCH"]
