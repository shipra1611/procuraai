from decimal import Decimal as D

from app.domain.rules.engine import validate_po
from app.domain.rules.models import (ContractPrice, MasterData, POLine, Product,
                                     PurchaseOrder, Supplier)

MD = MasterData(
    products={"A": Product(sku="A", mrp=D("100"), gst_rate=D("18"), moq=10)},
    suppliers={"S": Supplier(id="S", state="KA", mov=D("500"))},
    contract_prices=[ContractPrice(supplier_id="S", sku="A", price=D("80"))],
)


def po(**over):
    base = dict(po_number="P1", supplier_id="S", buyer_state="KA", tax_type="CGST_SGST",
                lines=[POLine(line_no=1, sku="A", qty=10, unit_price=D("80"),
                              gst_rate=D("18"), tax_amount=D("144.00"))],
                stated_subtotal=D("800.00"), stated_tax=D("144.00"), stated_total=D("944.00"))
    base.update(over)
    return PurchaseOrder(**base)


def line(**over):
    d = dict(line_no=1, sku="A", qty=10, unit_price=D("80"), gst_rate=D("18"), tax_amount=D("144.00"))
    d.update(over)
    return POLine(**d)


def test_clean_po_passes():
    r = validate_po(po(), MD)
    assert r.passed and r.codes == set()


def test_price_above_mrp_and_contract():
    r = validate_po(po(lines=[line(unit_price=D("110"), tax_amount=D("198.00"))],
                       stated_subtotal=D("1100"), stated_tax=D("198"), stated_total=D("1298")), MD)
    assert r.codes == {"PRICE_ABOVE_MRP", "CONTRACT_PRICE_MISMATCH"}


def test_moq():
    r = validate_po(po(lines=[line(qty=9, tax_amount=D("129.60"))],
                       stated_subtotal=D("720"), stated_tax=D("129.60"), stated_total=D("849.60")), MD)
    assert r.codes == {"MOQ_VIOLATION"}


def test_mov():
    md = MD.model_copy(update={"suppliers": {"S": Supplier(id="S", state="KA", mov=D("1000"))}})
    assert validate_po(po(), md).codes == {"MOV_VIOLATION"}


def test_gst_rate_and_amount():
    r = validate_po(po(lines=[line(gst_rate=D("12"), tax_amount=D("96.00"))],
                       stated_tax=D("96"), stated_total=D("896")), MD)
    assert r.codes == {"GST_RATE_MISMATCH"}
    r = validate_po(po(lines=[line(tax_amount=D("150.00"))],
                       stated_tax=D("150"), stated_total=D("950")), MD)
    assert r.codes == {"GST_AMOUNT_MISMATCH"}


def test_tax_type_interstate():
    assert validate_po(po(buyer_state="MH"), MD).codes == {"TAX_TYPE_MISMATCH"}
    assert validate_po(po(buyer_state="MH", tax_type="IGST"), MD).passed


def test_total_mismatch():
    assert validate_po(po(stated_total=D("999")), MD).codes == {"TOTAL_MISMATCH"}


def test_unknown_entities_are_errors_not_crashes():
    r = validate_po(po(supplier_id="X", lines=[line(sku="Z")]), MD)
    assert {"UNKNOWN_SUPPLIER", "UNKNOWN_PRODUCT"} <= r.codes and not r.passed


def test_tolerance_absorbs_one_paisa_rounding():
    r = validate_po(po(lines=[line(tax_amount=D("144.01"))],
                       stated_tax=D("144.01"), stated_total=D("944.01")), MD)
    assert r.passed


def test_uncontracted_item_is_warning_only():
    md = MD.model_copy(update={"contract_prices": []})
    r = validate_po(po(), md)
    assert r.codes == {"UNCONTRACTED_ITEM"} and r.passed
