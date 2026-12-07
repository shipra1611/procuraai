"""Synthetic procurement dataset with gold labels.

Clean POs are generated to satisfy every rule; then exactly one discrepancy
type is injected into a fraction of them. Gold labels record which finding
codes MUST be raised (including unavoidable side effects, e.g. a price above
MRP also differs from the contract price). The rules engine is evaluated
against these labels, and later the document extraction pipeline will be too.

Arithmetic here is deliberately independent of the engine's helpers.
"""
from __future__ import annotations

import argparse
import json
import random
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

STATES = ["KA", "MH", "TN", "DL", "GJ"]
GST_RATES = [Decimal(x) for x in ("5", "12", "18", "28")]
INJECTIONS = ["PRICE_ABOVE_MRP", "CONTRACT_PRICE_MISMATCH", "MOQ_VIOLATION", "MOV_VIOLATION",
              "GST_RATE_MISMATCH", "GST_AMOUNT_MISMATCH", "TAX_TYPE_MISMATCH", "TOTAL_MISMATCH"]


def q(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


SUP_A = ["Bharat", "Sri", "Apex", "Kaveri", "Zenith", "Madhav", "Orion", "Surya", "Delta", "Navkar",
         "Vishwa", "Ganga", "Lotus", "Prime", "Metro", "Royal", "Anand", "Tara", "Indus", "Vega"]
SUP_B = ["Steel", "Electricals", "Polymers", "Hardware", "Packaging", "Chemicals", "Textiles",
         "Fasteners", "Lubricants", "Cables", "Plastics", "Abrasives"]
SUP_C = ["Traders", "Industries", "Suppliers", "Enterprises", "Agencies", "Distributors", "Works"]
PRD_A = ["Copper", "Steel", "Nylon", "Rubber", "Brass", "Aluminium", "PVC", "Cotton", "Ceramic", "Carbon"]
PRD_B = ["Wire", "Bolt", "Gasket", "Washer", "Bearing", "Valve", "Sheet", "Rod", "Coupling", "Filter",
         "Bracket", "Clamp", "Hose"]


def build_master(rng: random.Random):
    products = {}
    pnames: set[str] = set()
    for i in range(40):
        sku = f"SKU{i:03d}"
        while True:
            nm = f"{rng.choice(PRD_A)} {rng.choice(PRD_B)} {rng.choice([6, 8, 10, 12, 16, 20, 25])}mm"
            if nm not in pnames:
                pnames.add(nm)
                break
        products[sku] = dict(sku=sku, name=nm, mrp=q(Decimal(rng.randint(50, 2000))),
                             gst_rate=rng.choice(GST_RATES), moq=rng.choice([1, 2, 5, 10, 20, 50]))
    suppliers, contract_prices = {}, []
    snames: set[str] = set()
    for i in range(8):
        sid = f"SUP{i:02d}"
        while True:
            sn = f"{rng.choice(SUP_A)} {rng.choice(SUP_B)} {rng.choice(SUP_C)}"
            if sn not in snames:
                snames.add(sn)
                break
        suppliers[sid] = dict(id=sid, name=sn, state=rng.choice(STATES),
                              mov=q(Decimal(rng.randint(5000, 20000))))
        for sku in rng.sample(list(products), 15):
            price = q(products[sku]["mrp"] * Decimal(str(round(rng.uniform(0.70, 0.95), 3))))
            contract_prices.append(dict(supplier_id=sid, sku=sku, price=price))
    return dict(products=products, suppliers=suppliers, contract_prices=contract_prices)


def finalize(po: dict) -> dict:
    """Recompute stated line tax and header totals from the lines as stated."""
    sub = tax = Decimal(0)
    for ln in po["lines"]:
        taxable = q(Decimal(ln["qty"]) * ln["unit_price"])
        ln["tax_amount"] = q(taxable * ln["gst_rate"] / 100)
        sub += taxable
        tax += ln["tax_amount"]
    po.update(stated_subtotal=sub, stated_tax=tax, stated_total=sub + tax)
    return po


def refresh_header(po: dict) -> dict:
    """Recompute header from lines' stated tax (keeps injected line errors isolated)."""
    sub = sum((q(Decimal(l["qty"]) * l["unit_price"]) for l in po["lines"]), Decimal(0))
    tax = sum((l["tax_amount"] for l in po["lines"]), Decimal(0))
    po.update(stated_subtotal=sub, stated_tax=tax, stated_total=sub + tax)
    return po


def subtotal(po: dict) -> Decimal:
    return sum((q(Decimal(l["qty"]) * l["unit_price"]) for l in po["lines"]), Decimal(0))


def clean_po(rng, master, n: int, supplier_id: str | None = None, buyer_state: str | None = None):
    sid = supplier_id or rng.choice(list(master["suppliers"]))
    sup = master["suppliers"][sid]
    cp = {c["sku"]: c["price"] for c in master["contract_prices"] if c["supplier_id"] == sid}
    skus = rng.sample(list(cp), rng.randint(2, 5))
    lines = []
    for i, sku in enumerate(skus, 1):
        p = master["products"][sku]
        lines.append(dict(line_no=i, sku=sku, qty=p["moq"] * rng.randint(1, 4),
                          unit_price=cp[sku], gst_rate=p["gst_rate"], tax_amount=Decimal(0)))
    po = dict(po_number=f"PO-{n:05d}", supplier_id=sid,
              buyer_state=buyer_state or rng.choice(STATES),
              tax_type="CGST_SGST", lines=lines)
    po["tax_type"] = "CGST_SGST" if sup["state"] == po["buyer_state"] else "IGST"
    # lift the order above MOV with headroom so one line can later be shrunk
    while subtotal(po) < sup["mov"] * Decimal("1.5"):
        ln = rng.choice(lines)
        ln["qty"] += master["products"][ln["sku"]]["moq"]
    return finalize(po)


def inject(rng, master, po: dict, kind: str):
    """Return (po, gold_codes) or None if this PO can't carry the injection."""
    sup = master["suppliers"][po["supplier_id"]]
    cp = {c["sku"]: c["price"] for c in master["contract_prices"] if c["supplier_id"] == po["supplier_id"]}
    ln = rng.choice(po["lines"])
    p = master["products"][ln["sku"]]
    if kind == "PRICE_ABOVE_MRP":
        ln["unit_price"] = q(p["mrp"] * Decimal("1.10"))
        finalize(po)
        return po, {"PRICE_ABOVE_MRP", "CONTRACT_PRICE_MISMATCH"}
    if kind == "CONTRACT_PRICE_MISMATCH":
        ln["unit_price"] = q(cp[ln["sku"]] * Decimal("1.04"))
        finalize(po)
        return po, {"CONTRACT_PRICE_MISMATCH"}
    if kind == "MOQ_VIOLATION":
        if p["moq"] < 2:
            return None
        ln["qty"] = p["moq"] - 1
        finalize(po)
        if subtotal(po) < sup["mov"]:
            return None  # would also trip MOV; try another PO
        return po, {"MOQ_VIOLATION"}
    if kind == "MOV_VIOLATION":
        cands = [s for s in cp if master["products"][s]["moq"] * cp[s] < sup["mov"]]
        if not cands:
            return None
        sku = rng.choice(cands)
        pm = master["products"][sku]
        po["lines"] = [dict(line_no=1, sku=sku, qty=pm["moq"], unit_price=cp[sku],
                            gst_rate=pm["gst_rate"], tax_amount=Decimal(0))]
        finalize(po)
        return po, {"MOV_VIOLATION"}
    if kind == "GST_RATE_MISMATCH":
        ln["gst_rate"] = rng.choice([r for r in GST_RATES if r != p["gst_rate"]])
        finalize(po)
        return po, {"GST_RATE_MISMATCH"}
    if kind == "GST_AMOUNT_MISMATCH":
        ln["tax_amount"] += Decimal("5.00")
        refresh_header(po)
        return po, {"GST_AMOUNT_MISMATCH"}
    if kind == "TAX_TYPE_MISMATCH":
        po["tax_type"] = "IGST" if po["tax_type"] == "CGST_SGST" else "CGST_SGST"
        return po, {"TAX_TYPE_MISMATCH"}
    if kind == "TOTAL_MISMATCH":
        po["stated_total"] += Decimal("25.00")
        return po, {"TOTAL_MISMATCH"}
    raise ValueError(kind)


def to_json(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    raise TypeError(type(obj))


def generate(n: int, seed: int = 7, defect_rate: float = 0.6):
    rng = random.Random(seed)
    master = build_master(rng)
    rows = []
    i = 0
    while len(rows) < n:
        i += 1
        po = clean_po(rng, master, i)
        gold: set[str] = set()
        kind = "CLEAN"
        if rng.random() < defect_rate:
            kind = rng.choice(INJECTIONS)
            res = inject(rng, master, po, kind)
            if res is None:
                continue
            po, gold = res
        rows.append(dict(po=po, gold=sorted(gold), kind=kind))
    return master, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="../data/synthetic_pos.jsonl")
    a = ap.parse_args()
    master, rows = generate(a.n, a.seed)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    (out.parent / "synthetic_master.json").write_text(json.dumps(master, default=to_json, indent=1))
    with out.open("w") as f:
        for r in rows:
            f.write(json.dumps(r, default=to_json) + "\n")
    print(f"wrote {len(rows)} POs -> {out}")


if __name__ == "__main__":
    main()
