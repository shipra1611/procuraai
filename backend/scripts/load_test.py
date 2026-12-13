"""Load test: concurrent PO create + validate through the real ASGI app against a real Postgres (RLS on).
In-process ASGI transport (no network); numbers are for relative comparison, not capacity planning.

  TEST_PG_ADMIN_DSN=postgresql://postgres@/postgres?host=/tmp/pgtest&port=5544 \\
  TEST_PG_APP_BASE='postgresql+asyncpg://procura_app:procura_app@/{db}?host=/tmp/pgtest&port=5544' \\
  JWT_SECRET=... python -m scripts.load_test --pos 300 --concurrency 20"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
import uuid
from urllib.parse import urlsplit
from pathlib import Path

import asyncpg
import httpx

from app import db
from app.auth import hash_password, issue_token

MIG = sorted((Path(__file__).parents[1] / "migrations").glob("00[12345]_*.sql"))


async def main(n_pos: int, conc: int, out: str):
    admin = os.environ["TEST_PG_ADMIN_DSN"]
    dbname = f"procura_load_{uuid.uuid4().hex[:6]}"
    root = await asyncpg.connect(admin)
    await root.execute(f"CREATE DATABASE {dbname}")
    adm = await asyncpg.connect(urlsplit(admin)._replace(path=f"/{dbname}").geturl())
    for m in MIG:
        await adm.execute(m.read_text())
    org, uid = uuid.uuid4(), uuid.uuid4()
    await adm.execute("INSERT INTO organizations(id,name) VALUES ($1,'L')", org)
    await adm.execute("INSERT INTO users(id,email,name,password_hash) VALUES ($1,'l@x','L',$2)", uid, hash_password("x"))
    await adm.execute("INSERT INTO memberships VALUES ($1,$2,'admin')", org, uid)
    os.environ.setdefault("JWT_SECRET", "x" * 48)
    db.init_engine(os.environ["TEST_PG_APP_BASE"].format(db=dbname))
    from app.main import app
    h = {"Authorization": f"Bearer {issue_token(uid, org, 'admin')}"}
    lat: dict[str, list[float]] = {"create": [], "validate": []}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=60) as c:
        s = (await c.post("/v1/suppliers", headers=h, json=dict(name="S", state="KA", mov="500"))).json()["id"]
        await c.post("/v1/products", headers=h, json=dict(sku="A", name="A", mrp="100", gst_rate="18", moq=10))
        await c.put(f"/v1/suppliers/{s}/contract-prices", headers=h, json=dict(sku="A", price="80"))
        sem = asyncio.Semaphore(conc)
        ids: list[str] = []

        async def create(i):
            async with sem:
                body = dict(po_number=f"L-{i}", supplier_id=s, buyer_state="KA", tax_type="CGST_SGST",
                            lines=[dict(line_no=1, sku="A", qty=10, unit_price="80", gst_rate="18", tax_amount="144.00")],
                            stated_subtotal="800.00", stated_tax="144.00", stated_total="944.00")
                t = time.perf_counter()
                r = await c.post("/v1/purchase-orders", headers=h, json=body)
                lat["create"].append(time.perf_counter() - t)
                assert r.status_code == 201, r.text
                ids.append(r.json()["id"])

        async def validate(pid):
            async with sem:
                t = time.perf_counter()
                r = await c.post(f"/v1/purchase-orders/{pid}/validate", headers=h)
                lat["validate"].append(time.perf_counter() - t)
                assert r.status_code == 200, r.text

        t0 = time.perf_counter()
        await asyncio.gather(*[create(i) for i in range(n_pos)])
        t1 = time.perf_counter()
        await asyncio.gather(*[validate(p) for p in ids])
        t2 = time.perf_counter()
    res = {}
    for k, (v, dur) in {"create": (lat["create"], t1 - t0), "validate": (lat["validate"], t2 - t1)}.items():
        v = sorted(v)
        q = lambda p: round(v[min(len(v) - 1, int(p * len(v)))] * 1000, 1)
        res[k] = dict(requests=len(v), concurrency=conc, throughput_rps=round(len(v) / dur, 1),
                      p50_ms=q(.5), p95_ms=q(.95), p99_ms=q(.99))
    states = await adm.fetch("SELECT state, count(*) n FROM workflows GROUP BY state")
    res["consistency"] = dict(workflows_by_state={r["state"]: r["n"] for r in states},
                              validation_runs=await adm.fetchval("SELECT count(*) FROM validation_runs"),
                              audit_rows=await adm.fetchval("SELECT count(*) FROM audit_logs"))
    res["note"] = "in-process ASGI, local Postgres, single machine; relative numbers only"
    await db.dispose_engine()
    await adm.close()
    await root.execute(f"DROP DATABASE {dbname} WITH (FORCE)")
    await root.close()
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--pos", type=int, default=300)
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--out", default="../docs/eval/load.json")
    a = ap.parse_args()
    asyncio.run(main(a.pos, a.concurrency, a.out))
