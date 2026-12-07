"""ERP adapters. The ERP is external: calls may fail before OR after taking effect, so the
contract is 'at-least-once delivery + idempotency key = exactly-once effect'."""
from __future__ import annotations

import json
from typing import Protocol
from uuid import UUID

from sqlalchemy import text

from app.db import tenant_tx


class ERPError(Exception):
    pass


class ERPAdapter(Protocol):
    async def create_po(self, org_id: UUID, key: str, payload: dict) -> dict: ...


class SimulatedERP:
    """Stores effects in erp_sim_orders keyed by (org, idempotency_key).
    fail_before: raise before taking effect. fail_after: take effect, then raise (ambiguous timeout)."""

    def __init__(self, fail_before: int = 0, fail_after: int = 0):
        self.fail_before, self.fail_after = fail_before, fail_after
        self.calls = 0

    async def create_po(self, org_id, key, payload):
        self.calls += 1
        if self.fail_before > 0:
            self.fail_before -= 1
            raise ERPError("connection refused")
        async with tenant_tx(org_id) as conn:
            await conn.execute(text(
                "INSERT INTO erp_sim_orders(org_id, idempotency_key, po_number, payload) "
                "VALUES (CAST(:o AS uuid), :k, :n, CAST(:p AS jsonb)) "
                "ON CONFLICT (org_id, idempotency_key) DO UPDATE SET received_count = erp_sim_orders.received_count + 1"),
                {"o": str(org_id), "k": key, "n": payload.get("po_number", ""), "p": json.dumps(payload)})
        if self.fail_after > 0:
            self.fail_after -= 1
            raise ERPError("timeout waiting for response")
        return {"erp_ref": f"ERP-{key}"}


class MCPERPAdapter:
    """Calls an ERP exposed as an MCP server (see app/mcp/erp_server.py) through an MCP client session."""

    def __init__(self, session):
        self.session = session

    async def create_po(self, org_id, key, payload):
        r = await self.session.call_tool("create_purchase_order",
                                         {"org_id": str(org_id), "idempotency_key": key, "payload": payload})
        if r.isError:
            raise ERPError(str(r.content))
        return json.loads(r.content[0].text)
