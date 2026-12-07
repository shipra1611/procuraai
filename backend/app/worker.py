"""Outbox worker: at-least-once delivery with leases, retries with backoff, dead-lettering,
and idempotent external effects. Safe to run many copies concurrently (FOR UPDATE SKIP LOCKED)."""
from __future__ import annotations

import asyncio
import logging
from uuid import UUID

from sqlalchemy import text

from app.db import tenant_tx
from app.erp import ERPAdapter, ERPError
from app.workflow import service as wf
from app.workflow.state_machine import State

log = logging.getLogger("procura.worker")


async def claim(batch: int = 10, lease: int = 60):
    async with tenant_tx(None) as conn:
        return (await conn.execute(text("SELECT * FROM claim_outbox(:b, :l)"), {"b": batch, "l": lease})).all()


async def _mark(conn, org_id, outbox_id, status: str | None = None, backoff: int | None = None):
    if status:
        await conn.execute(text("UPDATE outbox SET status=:s WHERE id=:i"), {"s": status, "i": outbox_id})
    elif backoff is not None:
        await conn.execute(text("UPDATE outbox SET next_attempt_at = now() + make_interval(secs => :b) WHERE id=:i"),
                           {"b": backoff, "i": outbox_id})


async def handle(msg, adapter: ERPAdapter, max_attempts: int = 5, base_backoff: int = 2) -> str:
    org = UUID(str(msg.org_id))
    po_id = UUID(msg.payload["po_id"])
    # 1) claim the work in the workflow (idempotent across retries and duplicate deliveries)
    async with tenant_tx(org) as conn:
        state = State((await conn.execute(text(
            "SELECT state FROM workflows WHERE subject_id=:s FOR UPDATE"), {"s": po_id})).scalar_one())
        if state == State.COMPLETED:
            await _mark(conn, org, msg.id, "sent")
            return "already_completed"
        if state not in (State.APPROVED, State.FAILED, State.EXECUTING):
            await _mark(conn, org, msg.id, "dead")
            await wf.audit(conn, org, None, "system", "outbox.dead", f"po:{po_id}", {"state": state.value})
            return "dead_wrong_state"
        if state in (State.APPROVED, State.FAILED):
            await wf.transition(conn, org, po_id, State.EXECUTING, None, {"attempt": msg.attempts}, "system")
    # 2) external effect, outside any DB transaction
    err = None
    try:
        await adapter.create_po(org, msg.idempotency_key, msg.payload)
    except ERPError as e:
        err = str(e)
    # 3) record the outcome
    async with tenant_tx(org) as conn:
        state = State((await conn.execute(text(
            "SELECT state FROM workflows WHERE subject_id=:s FOR UPDATE"), {"s": po_id})).scalar_one())
        if err is None:
            if state == State.EXECUTING:
                await wf.transition(conn, org, po_id, State.COMPLETED, None, {"erp": "ok"}, "system")
            await _mark(conn, org, msg.id, "sent")
            return "completed"
        if state == State.EXECUTING:
            await wf.transition(conn, org, po_id, State.FAILED, None, {"error": err}, "system")
        if msg.attempts >= max_attempts:
            await _mark(conn, org, msg.id, "dead")
            await wf.audit(conn, org, None, "system", "outbox.dead", f"po:{po_id}", {"error": err})
            return "dead"
        await _mark(conn, org, msg.id, backoff=base_backoff * 2 ** (msg.attempts - 1))
        return "retry"


async def process_batch(adapter: ERPAdapter, batch: int = 10, lease: int = 60, **kw) -> list[str]:
    msgs = await claim(batch, lease)
    return list(await asyncio.gather(*[handle(m, adapter, **kw) for m in msgs]))


async def run_forever(adapter: ERPAdapter, poll: float = 1.0):  # pragma: no cover
    while True:
        done = await process_batch(adapter)
        if not done:
            await asyncio.sleep(poll)


if __name__ == "__main__":  # pragma: no cover
    from app import config, db
    from app.erp import SimulatedERP
    logging.basicConfig(level=logging.INFO)
    db.init_engine(config.database_url())
    asyncio.run(run_forever(SimulatedERP()))
