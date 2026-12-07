"""Synthetic supplier contracts + retrieval questions with gold chunks."""
from __future__ import annotations

import random
from decimal import Decimal

CITIES = ["Mumbai", "Bengaluru", "Chennai", "Delhi", "Ahmedabad"]
BOILER = [
    "Neither party shall be liable for delays caused by events beyond its reasonable control, including natural disasters and government action.",
    "This Agreement constitutes the entire understanding between the parties and supersedes all prior negotiations.",
    "Any amendment must be in writing and signed by authorised representatives of both parties.",
    "Notices shall be sent by registered post or email to the addresses recorded in the schedule.",
    "The Supplier shall maintain adequate insurance for the duration of this Agreement.",
]


def price_row(style: str, sku: str, name: str, price: Decimal) -> str:
    if style == "table":
        return f"{sku} | {name} | INR {price} per unit"
    if style == "paren":
        return f"{sku} ({name}): INR {price} per unit"
    if style == "sentence":
        return f"The price of {sku} shall be Rs. {price} per unit."
    return f"Unit rate of INR {price} applies to {sku}."


def make_contract(rng: random.Random, buyer: str, supplier: dict, prices: list[tuple[str, str, Decimal]],
                  idx: int, style: str | None = None) -> dict:
    style = style or rng.choice(["table", "paren", "sentence", "unit_rate"])
    f = dict(
        pay_days=rng.choice([15, 30, 45, 60, 90]), interest=rng.choice([1.0, 1.5, 2.0]),
        lead=rng.choice([5, 7, 10, 14, 21]), pen=rng.choice([0.25, 0.5, 1.0]), cap=rng.choice([5, 10]),
        warranty=rng.choice([6, 12, 18, 24]), notice=rng.choice([30, 60, 90]), city=rng.choice(CITIES))
    sname = supplier["name"]
    body = [("SUPPLY AGREEMENT", f"Agreement No. AGR-2026-{idx:03d} between {buyer} (the Buyer) and {sname} (the Supplier), "
             f"effective 01-Apr-2026 to 31-Mar-2027.")]
    pr_rows = [price_row(style, s, n, p) for s, n, p in prices]
    body.append(("1. PRICING", ["The Supplier shall supply the following goods at the prices below. Prices are exclusive of GST."]
                 + pr_rows))
    body.append(("2. PAYMENT TERMS", [f"The Buyer shall pay each valid invoice within {f['pay_days']} days of receipt.",
                 f"Late payments shall carry interest at {f['interest']}% per month."]))
    body.append(("3. DELIVERY AND LEAD TIME", [f"The Supplier shall deliver goods within {f['lead']} days of the purchase order date.",
                 rng.choice(BOILER)]))
    body.append(("4. DELAY PENALTIES", [f"For each day of delay the Supplier shall pay liquidated damages of {f['pen']}% of the order value, "
                 f"capped at {f['cap']}% of the order value."]))
    body.append(("5. WARRANTY AND QUALITY", [f"The Supplier warrants the goods against defects for {f['warranty']} months from delivery.",
                 rng.choice(BOILER)]))
    body.append(("6. TERMINATION", [f"Either party may terminate this Agreement by giving {f['notice']} days written notice.",
                 rng.choice(BOILER)]))
    body.append(("7. GOVERNING LAW", [f"This Agreement is governed by Indian law and the courts at {f['city']} shall have exclusive jurisdiction.",
                 rng.choice(BOILER)]))
    text = "\n\n".join(f"{h}\n" + ("\n".join(b) if isinstance(b, list) else b) for h, b in body)
    return dict(supplier_id=supplier["id"], supplier_name=sname, text=text, facts=f,
                prices={s: str(p) for s, _, p in prices}, style=style)


QUESTION_TEMPLATES = {
    "payment": ["What are the payment terms for {s}?", "How many days does the buyer have to pay {s}'s invoices?",
                "{s} invoice payment period"],
    "interest": ["What interest applies to late payments to {s}?", "late payment interest rate {s} contract"],
    "lead": ["What is the delivery lead time for {s}?", "How quickly must {s} deliver after a PO?"],
    "penalty": ["What penalty applies if {s} delivers late?", "liquidated damages for delay {s}"],
    "warranty": ["How long is the warranty from {s}?", "{s} defect warranty period months"],
    "termination": ["What notice period is needed to terminate the agreement with {s}?", "terminate contract {s} notice days"],
    "law": ["Which courts have jurisdiction in the {s} agreement?", "{s} governing law and jurisdiction city"],
    "price": ["What is the agreed price of {k} for {s}?", "{s} contract price {k}"],
}
SECTION_OF = {"payment": "2. PAYMENT TERMS", "interest": "2. PAYMENT TERMS", "lead": "3. DELIVERY AND LEAD TIME",
              "penalty": "4. DELAY PENALTIES", "warranty": "5. WARRANTY AND QUALITY",
              "termination": "6. TERMINATION", "law": "7. GOVERNING LAW", "price": "1. PRICING"}


def make_questions(rng: random.Random, contracts: list[dict], per_contract: int = 6) -> list[dict]:
    qs = []
    for c in contracts:
        kinds = rng.sample(list(QUESTION_TEMPLATES), per_contract)
        for k in kinds:
            sku = rng.choice(list(c["prices"])) if k == "price" else ""
            q = rng.choice(QUESTION_TEMPLATES[k]).format(s=c["supplier_name"], k=sku)
            qs.append(dict(q=q, kind=k, supplier_id=c["supplier_id"], supplier_name=c["supplier_name"],
                           section=SECTION_OF[k], sku=sku))
    return qs
