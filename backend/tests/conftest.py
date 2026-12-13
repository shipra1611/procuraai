"""DB-backed integration fixtures.

Set TEST_PG_ADMIN_DSN (superuser DSN for asyncpg, e.g. postgresql://postgres@/postgres?host=/tmp/pgtest&port=5544)
and TEST_PG_APP_BASE (e.g. postgresql+asyncpg://procura_app:procura_app@/{db}?host=/tmp/pgtest&port=5544).
Tests that need the database are skipped when these are not set.
"""
import os
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import httpx
import pytest
import pytest_asyncio

from app import db
from app.auth import hash_password

MIGRATIONS = sorted((Path(__file__).parents[1] / "migrations").glob("00[12345]_*.sql"))
ORG_A = uuid.UUID("00000000-0000-0000-0000-00000000000a")
ORG_B = uuid.UUID("00000000-0000-0000-0000-00000000000b")
USERS = {  # name -> (org, role)
    "a_buyer": (ORG_A, "buyer"), "a_viewer": (ORG_A, "viewer"),
    "a_approver": (ORG_A, "approver"), "b_buyer": (ORG_B, "buyer"),
}


def _need_pg():
    if not (os.environ.get("TEST_PG_ADMIN_DSN") and os.environ.get("TEST_PG_APP_BASE")):
        pytest.skip("TEST_PG_ADMIN_DSN / TEST_PG_APP_BASE not set")


@pytest_asyncio.fixture(scope="session")
async def pg():
    _need_pg()
    os.environ["JWT_SECRET"] = "x" * 48
    dbname = f"procura_it_{uuid.uuid4().hex[:8]}"
    admin_dsn = os.environ["TEST_PG_ADMIN_DSN"]
    root = await asyncpg.connect(admin_dsn)
    await root.execute(f"CREATE DATABASE {dbname}")
    await root.close()
    adm_dsn = urlsplit(admin_dsn)._replace(path=f"/{dbname}").geturl()  # with or without ?query
    adm = await asyncpg.connect(adm_dsn)
    for m in MIGRATIONS:
        await adm.execute(m.read_text())
    await adm.execute("INSERT INTO organizations(id,name) VALUES ($1,'A'),($2,'B')", ORG_A, ORG_B)
    ids = {}
    for name, (org, role) in USERS.items():
        uid = uuid.uuid4()
        ids[name] = uid
        await adm.execute("INSERT INTO users(id,email,name,password_hash) VALUES ($1,$2,$3,$4)",
                          uid, f"{name}@x.com", name, hash_password(f"pw-{name}"))
        await adm.execute("INSERT INTO memberships(org_id,user_id,role) VALUES ($1,$2,$3)", org, uid, role)
    db.init_engine(os.environ["TEST_PG_APP_BASE"].format(db=dbname))
    yield adm, ids
    await db.dispose_engine()
    await adm.close()
    root = await asyncpg.connect(admin_dsn)
    await root.execute(f"DROP DATABASE {dbname} WITH (FORCE)")
    await root.close()


@pytest_asyncio.fixture(scope="session")
async def client(pg):
    from app.main import app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def login(client, name):
    org = USERS[name][0]
    r = await client.post("/v1/auth/login", json={"email": f"{name}@x.com", "password": f"pw-{name}",
                                                   "org_id": str(org)})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest_asyncio.fixture(scope="session")
async def world(pg, client):
    """Org A: supplier S (KA, MOV 500), product A (MRP 100, 18%, MOQ 10), contract 80."""
    h = await login(client, "a_buyer")
    ha = await login(client, "a_approver")
    s = await client.post("/v1/suppliers", headers=h, json=dict(name="S", state="KA", mov="500"))
    assert s.status_code == 201, s.text
    p = await client.post("/v1/products", headers=h,
                          json=dict(sku="A", name="Item A", mrp="100", gst_rate="18", moq=10))
    assert p.status_code == 201, p.text
    r = await client.put(f"/v1/suppliers/{s.json()['id']}/contract-prices", headers=ha,
                         json=dict(sku="A", price="80"))
    assert r.status_code == 204, r.text
    return dict(h=h, ha=ha, hv=await login(client, "a_viewer"), supplier=s.json()["id"])
