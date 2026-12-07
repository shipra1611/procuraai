"""Transactional workflow transitions with row locking, event log and audit."""
from __future__ import annotations

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.workflow.state_machine import State, check_transition


async def audit(conn: AsyncConnection, org_id: UUID, actor_id: UUID | None, actor_type: str,
                action: str, resource: str | None = None, detail: dict | None = None) -> None:
    await conn.execute(text(
        "INSERT INTO audit_logs(org_id, actor_id, actor_type, action, resource, detail) "
        "VALUES (CAST(:o AS uuid), CAST(:a AS uuid), :t, :act, :r, CAST(:d AS jsonb))"),
        {"o": str(org_id), "a": str(actor_id) if actor_id else None, "t": actor_type,
         "act": action, "r": resource, "d": json.dumps(detail or {})})


async def create_workflow(conn: AsyncConnection, org_id: UUID, subject_type: str,
                          subject_id: UUID, actor_id: UUID) -> UUID:
    wid = (await conn.execute(text(
        "INSERT INTO workflows(org_id, subject_type, subject_id) "
        "VALUES (CAST(:o AS uuid), :t, CAST(:s AS uuid)) RETURNING id"),
        {"o": str(org_id), "t": subject_type, "s": str(subject_id)})).scalar_one()
    await conn.execute(text(
        "INSERT INTO workflow_events(org_id, workflow_id, from_state, to_state, actor_id) "
        "VALUES (CAST(:o AS uuid), :w, NULL, 'DRAFT', CAST(:a AS uuid))"),
        {"o": str(org_id), "w": wid, "a": str(actor_id)})
    return wid


async def transition(conn: AsyncConnection, org_id: UUID, subject_id: UUID, target: State,
                     actor_id: UUID | None, payload: dict | None = None, actor_type: str = "user") -> State:
    """Lock the workflow row, validate in Python, update (DB trigger re-validates), log."""
    row = (await conn.execute(text(
        "SELECT id, state FROM workflows WHERE subject_id = CAST(:s AS uuid) FOR UPDATE"),
        {"s": str(subject_id)})).one()
    current = State(row.state)
    check_transition(current, target)
    await conn.execute(text("UPDATE workflows SET state = :t WHERE id = :w"),
                       {"t": target.value, "w": row.id})
    await conn.execute(text(
        "INSERT INTO workflow_events(org_id, workflow_id, from_state, to_state, actor_id, payload) "
        "VALUES (CAST(:o AS uuid), :w, :f, :t, CAST(:a AS uuid), CAST(:p AS jsonb))"),
        {"o": str(org_id), "w": row.id, "f": current.value, "t": target.value,
         "a": str(actor_id) if actor_id else None, "p": json.dumps(payload or {})})
    await audit(conn, org_id, actor_id, actor_type, f"workflow.{target.value.lower()}",
                f"workflow:{row.id}", {"from": current.value})
    return target
