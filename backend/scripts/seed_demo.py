"""Seed a demo organisation with ~1000 decided purchase orders through the real API.

    python -m scripts.seed_demo --admin-dsn postgresql://procura:procura@postgres:5432/procura --api http://localhost:8000

What it creates (all synthetic, from the same generator the evals use):
  * an org, 2 buyers, 2 approvers, 1 viewer; 8 suppliers, 40 products, contract prices
  * --pos purchase orders (default 1000) that cover every case: clean POs, and each of the 8 defect types
    (price above MRP, contract price mismatch, MOQ, MOV, GST rate, GST amount, tax type, total mismatch)
  * every PO goes through the real workflow: validate -> submit -> approve / reject (four-eyes enforced),
    flagged POs that are approved carry an override reason; a few stay pending or only validated
  * ~10% of POs enter through document extraction (text PDFs and simulated scans read by OCR), confirmed by a human
  * shadow-mode decisions for a share of POs
After the ERP worker drains the outbox, timestamps are spread over the last 12 weeks (a superuser UPDATE with
triggers disabled, because the audit tables are append-only for the app role) so the dashboard has history.
Prints the org id and credentials. Demo data only.
"""
import argparse
import asyncio
import random
import uuid
from datetime import datetime, timedelta

import asyncpg
import httpx

from app.auth import hash_password
from app.extraction.pdfgen import TEMPLATES, render_po_pdf, scan_pdf
from scripts.generate_synthetic import generate

ORG = uuid.UUID("00000000-0000-0000-0000-0000000000d0")
USERS = [("buyer@demo.test", "Asha Rao", "buyer"), ("buyer2@demo.test", "Vikram Shah", "buyer"),
         ("approver@demo.test", "Meera Iyer", "approver"), ("approver2@demo.test", "Rohan Das", "approver"),
         ("viewer@demo.test", "Demo Viewer", "viewer")]
PASSWORD = __import__("os").environ.get("DEMO_PASSWORD", "demo-password")
REJECT_REASONS = ["Price not as per contract", "Quantity below minimum order quantity", "Below supplier minimum order value",
                  "GST does not match product master", "Tax type wrong for the ship-to state", "Totals do not add up",
                  "Duplicate request, raised again by site", "Not needed this quarter"]
OVERRIDE_REASONS = ["Supplier confirmed one-time price in writing; approved by procurement head",
                    "Urgent plant shutdown requirement, MOQ waived by supplier", "Price revision agreed, contract update pending",
                    "Minor rounding difference accepted per policy", "Consolidated with next order to meet MOV"]


async def bootstrap(dsn: str) -> None:
    c = await asyncpg.connect(dsn)
    try:
        await c.execute("INSERT INTO organizations(id,name) VALUES ($1,'Demo Org') ON CONFLICT DO NOTHING", ORG)
        for email, name, role in USERS:
            uid = await c.fetchval("SELECT id FROM users WHERE email=$1", email) or uuid.uuid4()
            await c.execute("INSERT INTO users(id,email,name,password_hash) VALUES ($1,$2,$3,$4) ON CONFLICT (email) DO NOTHING",
                            uid, email, name, hash_password(PASSWORD))
            await c.execute("INSERT INTO memberships(org_id,user_id,role) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING", ORG, uid, role)
    finally:
        await c.close()


async def login(api: httpx.AsyncClient, email: str) -> dict:
    r = await api.post("/v1/auth/login", json=dict(email=email, password=PASSWORD, org_id=str(ORG)))
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def body(po: dict, sup_ids: dict) -> dict:
    d = dict(po_number=po["po_number"], supplier_id=sup_ids[po["supplier_id"]], buyer_state=po["buyer_state"],
             tax_type=po["tax_type"], stated_subtotal=str(po["stated_subtotal"]), stated_tax=str(po["stated_tax"]),
             stated_total=str(po["stated_total"]),
             lines=[dict(line_no=l["line_no"], sku=l["sku"], qty=int(l["qty"]), unit_price=str(l["unit_price"]),
                         gst_rate=str(l["gst_rate"]), tax_amount=str(l["tax_amount"])) for l in po["lines"]])
    return d


def plan(rng: random.Random, flagged: bool) -> str:
    x = rng.random()
    if not flagged:
        return "approve" if x < 0.90 else "reject" if x < 0.95 else "pending" if x < 0.98 else "validated"
    return "reject" if x < 0.50 else "override" if x < 0.88 else "pending" if x < 0.96 else "validated"


async def main(a) -> None:
    rng = random.Random(a.seed)
    if a.backdate_only:
        c = await asyncpg.connect(a.admin_dsn)
        await backdate(c, rng)
        await c.close()
        return
    await bootstrap(a.admin_dsn)
    master, rows = generate(a.pos, seed=a.seed, defect_rate=0.45)
    async with httpx.AsyncClient(base_url=a.api, timeout=120, limits=httpx.Limits(max_connections=24)) as api:
        buyers = [await login(api, u[0]) for u in USERS if u[2] == "buyer"]
        approvers = [await login(api, u[0]) for u in USERS if u[2] == "approver"]

        sup_ids: dict[str, str] = {}
        for sid, s in master["suppliers"].items():
            r = await api.post("/v1/suppliers", headers=buyers[0], json=dict(name=s["name"], state=s["state"], mov=str(s["mov"])))
            r.raise_for_status()
            sup_ids[sid] = r.json()["id"]
        for sku, p in master["products"].items():
            (await api.post("/v1/products", headers=buyers[0], json=dict(
                sku=sku, name=p["name"], mrp=str(p["mrp"]), gst_rate=str(p["gst_rate"]), moq=p["moq"]))).raise_for_status()
        for cp in master["contract_prices"]:
            (await api.put(f"/v1/suppliers/{sup_ids[cp['supplier_id']]}/contract-prices", headers=approvers[0],
                           json=dict(sku=cp["sku"], price=str(cp["price"])))).raise_for_status()
        print(f"master data: {len(sup_ids)} suppliers, {len(master['products'])} products, {len(master['contract_prices'])} contract prices")

        from app.extraction.ocr import tesseract_available
        use_scans = tesseract_available()
        if not use_scans:
            print("tesseract not found: skipping scanned-document intake (text PDFs only)")
        doc_idx = set(rng.sample(range(len(rows)), min(a.docs, len(rows))))
        sem = asyncio.Semaphore(12)
        stats: dict[str, int] = {}
        made: list[dict] = []

        async def one(i: int, r: dict):
            po = r["po"]
            buyer = buyers[i % len(buyers)]
            appr = approvers[rng.randrange(len(approvers))]
            async with sem:
                scan_level = None
                if i in doc_idx:
                    tpl = TEMPLATES[i % 3]
                    pdf = render_po_pdf(po, master, tpl, rng, rng.choice([0, 1, 1, 2]))
                    if use_scans and rng.random() < 0.35:
                        scan_level = rng.choice([0, 1, 1, 2])
                        pdf = scan_pdf(pdf, rng, scan_level)
                    ex = await api.post("/v1/extractions", headers=buyer, files={"file": (f"{po['po_number']}.pdf", pdf, "application/pdf")})
                    if ex.status_code != 201:
                        stats["extraction_failed"] = stats.get("extraction_failed", 0) + 1
                        return
                    c = await api.post(f"/v1/extractions/{ex.json()['id']}/confirm", headers=buyer, json=body(po, sup_ids))
                    if c.status_code != 201:
                        stats["confirm_failed"] = stats.get("confirm_failed", 0) + 1
                        return
                    pid = c.json()["id"]
                else:
                    c = await api.post("/v1/purchase-orders", headers=buyer, json=body(po, sup_ids))
                    if c.status_code != 201:
                        stats["create_failed"] = stats.get("create_failed", 0) + 1
                        return
                    pid = c.json()["id"]
                v = await api.post(f"/v1/purchase-orders/{pid}/validate", headers=buyer)
                v.raise_for_status()
                flagged = not v.json()["latest_validation"]["passed"]
                decision = plan(rng, flagged)
                final = "VALIDATED"
                if decision != "validated":
                    (await api.post(f"/v1/purchase-orders/{pid}/submit", headers=buyer)).raise_for_status()
                    final = "PENDING_APPROVAL"
                    if decision in ("approve", "override"):
                        d = await api.post(f"/v1/purchase-orders/{pid}/approve", headers=appr,
                                           json=dict(reason=rng.choice(OVERRIDE_REASONS) if flagged else None))
                        d.raise_for_status()
                        final = "APPROVED"
                    elif decision == "reject":
                        (await api.post(f"/v1/purchase-orders/{pid}/reject", headers=appr,
                                        json=dict(reason=rng.choice(REJECT_REASONS)))).raise_for_status()
                        final = "REJECTED"
                if final in ("APPROVED", "REJECTED") and rng.random() < 0.35:
                    await api.post("/v1/shadow/decisions", headers=buyer, json=dict(
                        po_id=pid, human_decision="approve" if final == "APPROVED" else "reject",
                        note="recorded during shadow period"))
                key = f"{r['kind']}/{final}"
                stats[key] = stats.get(key, 0) + 1
                made.append(dict(po_number=po["po_number"], final=final, scan=scan_level))

        await asyncio.gather(*(one(i, r) for i, r in enumerate(rows)))
        print(f"created {len(made)} POs; failures: { {k: v for k, v in stats.items() if 'failed' in k} or 'none'}")

    # ---- wait for the ERP worker to execute approved POs, then spread timestamps over 12 weeks
    c = await asyncpg.connect(a.admin_dsn)
    try:
        for _ in range(a.wait):
            n = await c.fetchval("SELECT count(*) FROM outbox WHERE status='pending' AND org_id=$1", ORG)
            if n == 0:
                break
            await asyncio.sleep(1)
        else:
            print("note: the ERP worker did not drain the outbox in time; some approved POs stay APPROVED/EXECUTING")
        await backdate(c, rng)
    finally:
        await c.close()
    print(f"\nDemo ready ({datetime.now():%H:%M}).\n  org id:   {ORG}\n  users:    " + ", ".join(u[0] for u in USERS) +
          f"\n  password: {PASSWORD}")


async def backdate(c: asyncpg.Connection, rng: random.Random) -> None:
    pos = await c.fetch("SELECT po.id, po.po_number, w.state, w.id AS wid FROM purchase_orders po "
                        "JOIN workflows w ON w.subject_id = po.id WHERE po.org_id=$1", ORG)
    await c.execute("CREATE TEMP TABLE shift(po_id uuid, wid uuid, shift interval, delay interval)")
    recs = []
    for r in pos:
        open_ = r["state"] in ("PENDING_APPROVAL", "VALIDATED", "DRAFT")
        if open_:
            sh, dl = rng.uniform(0.3, 4 * 24), 0.0
        else:
            sh = rng.betavariate(1, 1.7) * 84 * 24 + 48
            dl = rng.lognormvariate(2.4, 0.8)   # hours from submission to decision (median ~11h)
            dl = min(dl, 70.0)
        recs.append((r["id"], r["wid"], timedelta(hours=sh), timedelta(hours=dl)))
    await c.executemany("INSERT INTO shift VALUES ($1,$2,$3,$4)", recs)
    async with c.transaction():
        await c.execute("SET LOCAL session_replication_role = replica")   # bypass append-only triggers for this seed only
        await c.execute("UPDATE purchase_orders t SET created_at = now() - s.shift FROM shift s WHERE t.id = s.po_id")
        await c.execute("UPDATE workflows t SET created_at = now() - s.shift, updated_at = now() - s.shift + s.delay "
                        "FROM shift s WHERE t.id = s.wid")
        await c.execute("UPDATE validation_runs t SET created_at = now() - s.shift FROM shift s WHERE t.po_id = s.po_id")
        await c.execute("UPDATE workflow_events t SET created_at = now() - s.shift + CASE WHEN t.to_state IN "
                        "('APPROVED','REJECTED','EXECUTING','COMPLETED','FAILED') THEN s.delay ELSE interval '0' END "
                        "FROM shift s WHERE t.workflow_id = s.wid")
        await c.execute("UPDATE approvals t SET created_at = now() - s.shift, "
                        "decided_at = CASE WHEN t.decided_at IS NULL THEN NULL ELSE now() - s.shift + s.delay END "
                        "FROM shift s WHERE t.workflow_id = s.wid")
        await c.execute("UPDATE extractions t SET created_at = now() - s.shift FROM shift s WHERE t.po_id = s.po_id")
        await c.execute("UPDATE shadow_decisions t SET created_at = now() - s.shift + s.delay FROM shift s WHERE t.po_id = s.po_id")
        await c.execute("UPDATE outbox t SET created_at = now() - s.shift + s.delay FROM shift s WHERE t.payload->>'po_id' = s.po_id::text")
        await c.execute("UPDATE erp_sim_orders t SET created_at = now() - s.shift + s.delay "
                        "FROM shift s WHERE t.idempotency_key = 'po:' || s.po_id::text || ':erp.create_po'")
        await c.execute("UPDATE audit_logs t SET created_at = now() - s.shift FROM shift s "
                        "WHERE t.org_id = $1 AND t.resource LIKE '%' || s.po_id::text", ORG)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--admin-dsn", required=True)
    p.add_argument("--api", default="http://localhost:8000")
    p.add_argument("--pos", type=int, default=1000)
    p.add_argument("--docs", type=int, default=100, help="how many POs enter through PDF extraction")
    p.add_argument("--backdate-only", action="store_true", help="only re-spread timestamps of an already seeded org")
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--wait", type=int, default=240, help="seconds to wait for the ERP worker to drain the outbox")
    asyncio.run(main(p.parse_args()))
