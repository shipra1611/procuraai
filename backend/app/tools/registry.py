"""One typed tool layer, two front doors (the agent and the MCP server).

Every call is: schema-validated -> role-checked -> executed with the caller's tenant context
(so RLS applies) -> time-limited. Write tools are flagged and are NOT offered unless the caller opts in.
There is deliberately no approve/reject/execute tool: those decisions belong to humans."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.api import routes, routes_docs, routes_ops
from app.auth import ROLE_RANK, Principal
from app.obs import span
from app.workflow.state_machine import State


class ToolError(Exception):
    pass


@dataclass
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    min_role: str
    writes: bool
    handler: Callable[[Principal, BaseModel], Awaitable[dict]]


class PoId(BaseModel):
    po_id: UUID


class ListPOs(BaseModel):
    state: str | None = Field(default=None, description="DRAFT, VALIDATED, PENDING_APPROVAL, APPROVED, ...")
    limit: int = Field(default=20, ge=1, le=100)

    @field_validator("state")
    @classmethod
    def upper_state(cls, v: str | None) -> str | None:
        if not v:
            return None
        name = v.strip().upper().replace(" ", "_").replace("-", "_")
        if name not in State.__members__:  # an unknown filter must not look like "no such orders"
            raise ValueError(f"unknown state '{v}'; use one of {', '.join(State.__members__)}")
        return name


class SearchContracts(BaseModel):
    query: str = Field(min_length=2)
    supplier_id: UUID | None = None


class SupplierId(BaseModel):
    supplier_id: UUID


class SupplierName(BaseModel):
    name: str = Field(min_length=1)


def _dump(x):
    if isinstance(x, list):  # list tools must reach the model as JSON, not Python reprs
        return [_dump(i) for i in x]
    return x.model_dump(mode="json") if hasattr(x, "model_dump") else x


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("list_purchase_orders", "List purchase orders, optionally filtered by workflow state.", ListPOs, "viewer", False,
         lambda p, a: _w(routes_ops.list_pos(a.state, a.limit, p))),
    Tool("get_purchase_order", "Get one purchase order with its latest validation findings.", PoId, "viewer", False,
         lambda p, a: _w(routes.get_po(a.po_id, p))),
    Tool("explain_purchase_order", "Chronological decision trail and a plain-language 'why' for a PO.", PoId, "viewer", False,
         lambda p, a: _w(routes_ops.explain(a.po_id, None, p))),
    Tool("validate_purchase_order", "WRITE: run and record deterministic validation (price, MRP, MOQ, MOV, GST, totals, contract price).",
         PoId, "buyer", True, lambda p, a: _w(routes.validate(a.po_id, p))),
    Tool("search_contracts", "Search supplier contracts; returns cited clauses.", SearchContracts, "viewer", False,
         lambda p, a: _w(routes_docs.search_contracts(a.query, a.supplier_id, 5, "hybrid+rerank", p))),
    Tool("resolve_supplier", "Match a messy supplier name to a supplier in master data.", SupplierName, "viewer", False,
         lambda p, a: _w(routes_ops.resolve_supplier(routes_ops.ResolveIn(name=a.name), p))),
    Tool("get_supplier_scorecard", "Validation and workflow history summary for a supplier.", SupplierId, "viewer", False,
         lambda p, a: _w(routes_ops.scorecard(a.supplier_id, p))),
    Tool("request_approval", "WRITE: submit a validated PO for human approval. Does not approve anything.", PoId,
         "buyer", True, lambda p, a: _w(routes_ops.submit(a.po_id, p))),
]}


async def _w(coro) -> dict:
    return _dump(await coro)


def available(p: Principal, allow_writes: bool = False) -> list[Tool]:
    return [t for t in TOOLS.values() if ROLE_RANK[p.role] >= ROLE_RANK[t.min_role] and (allow_writes or not t.writes)]


def specs(p: Principal, allow_writes: bool = False) -> list[dict]:
    return [dict(name=t.name, description=t.description, parameters=t.input_model.model_json_schema())
            for t in available(p, allow_writes)]


async def call_tool(name: str, args: dict, p: Principal, allow_writes: bool = False, timeout: float = 20.0):
    tool = next((t for t in available(p, allow_writes) if t.name == name), None)
    if tool is None:  # unknown, above the caller's role, or a write tool without opt-in: all look the same
        raise ToolError(f"tool '{name}' is not available")
    try:
        parsed = tool.input_model.model_validate(args)
    except ValidationError as e:
        raise ToolError(f"invalid arguments: {e.errors()[0]['msg']}")
    with span("tool", tool=name, org=p.org_id, user=p.user_id):
        try:
            return await asyncio.wait_for(tool.handler(p, parsed), timeout)
        except HTTPException as e:
            raise ToolError(f"{e.status_code}: {e.detail}")
        except asyncio.TimeoutError:
            raise ToolError("tool timed out")