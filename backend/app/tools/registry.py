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
from sqlalchemy import text

from app.api import routes, routes_docs, routes_ops
from app.auth import ROLE_RANK, Principal
from app.db import tenant_tx
from app.resolution.matcher import Matcher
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
    po_id: str = Field(min_length=1, description="PO number such as HO-204, or the order's id")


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
    supplier_name: str | None = Field(default=None, description="Set this when the question is about one supplier")


class SupplierId(BaseModel):
    supplier_id: UUID


class SupplierName(BaseModel):
    name: str = Field(min_length=1)


def _dump(x):
    if isinstance(x, list):  # list tools must reach the model as JSON, not Python reprs
        return [_dump(i) for i in x]
    return x.model_dump(mode="json") if hasattr(x, "model_dump") else x


async def _po_id(p: Principal, ref: str) -> UUID:
    """Accept an order id or a PO number. Row-level security keeps the lookup inside the caller's org."""
    try:
        return UUID(ref)
    except ValueError:
        pass
    async with tenant_tx(p.org_id) as conn:
        row = (await conn.execute(text(  # any letter case; an exact match wins
            "SELECT id FROM purchase_orders WHERE upper(po_number)=upper(:n) ORDER BY po_number=:n DESC LIMIT 1"),
            {"n": ref.strip()})).first()
    if not row:
        raise HTTPException(404, "purchase order not found")
    return row.id


async def _suppliers(p: Principal) -> dict[str, str]:
    async with tenant_tx(p.org_id) as conn:
        return {str(r.id): r.name for r in (await conn.execute(text("SELECT id, name FROM suppliers"))).all()}


async def _list_pos(p: Principal, a: ListPOs) -> list[dict]:
    """One compact row per order, so the answer to "what is flagged?" is in the list itself."""
    rows, names = _dump(await routes_ops.list_pos(a.state, a.limit, p)), await _suppliers(p)
    out = []
    for r in rows:
        v = r["latest_validation"]
        out.append(dict(po_number=r["po_number"], supplier=names.get(r["supplier_id"]), supplier_id=r["supplier_id"],
                        state=r["state"], total_inr=r["stated_total"],
                        validation="not validated" if v is None else "passed" if v["passed"] else "failed",
                        errors=sorted({f["code"] for f in v["findings"] if f["severity"] == "error"}) if v else []))
    return out


async def _one_po(p: Principal, ref: str, call) -> dict:
    """Run a single-order call and name the supplier in its result."""
    r = _dump(await call(await _po_id(p, ref)))
    return dict(r, supplier=(await _suppliers(p)).get(r["supplier_id"]))


async def _scorecard(p: Principal, supplier_id: UUID) -> dict:
    r = await routes_ops.scorecard(supplier_id, p)
    clean = round(r["clean_rate"] * r["n_validated"]) if r["n_validated"] else 0
    return dict(supplier=r["supplier"], orders=r["n_pos"], validated_orders=r["n_validated"],
                validated_orders_without_errors=clean, validated_orders_with_errors=r["n_validated"] - clean,
                orders_per_error_code=dict(r["top_error_codes"]), orders_per_state=r["by_state"],
                total_value_inr_all_orders_including_rejected=r["total_value"])


async def _search(p: Principal, a: SearchContracts) -> dict:
    """Every passage names its supplier, and a supplier who is not on record gets no passages at all."""
    names = await _suppliers(p)
    sid = a.supplier_id
    if a.supplier_name and not sid:
        best = Matcher(names).resolve(a.supplier_name)
        if not best:
            return dict(passages=[], note=f"No supplier called '{a.supplier_name}' is on record.")
        sid = UUID(best.key)
    r = await routes_docs.search_contracts(a.query, sid, 5, "hybrid+rerank", p)
    passages = [dict(supplier=names.get(h["supplier_id"]), section=h["section"], text=h["text"]) for h in r["hits"]]
    return dict(passages=passages, note="Each passage applies only to the supplier named on it. If the supplier "
                "asked about is not named on any passage, say there is no contract on record for them.")


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("list_purchase_orders", "List purchase orders with supplier, total and latest validation result, "
         "optionally filtered by workflow state.", ListPOs, "viewer", False, lambda p, a: _list_pos(p, a)),
    Tool("get_purchase_order", "Get one purchase order with its latest validation findings.", PoId, "viewer", False,
         lambda p, a: _one_po(p, a.po_id, lambda i: routes.get_po(i, p))),
    Tool("explain_purchase_order", "Chronological decision trail and a plain-language 'why' for a PO.", PoId, "viewer", False,
         lambda p, a: _explain(p, a.po_id)),
    Tool("validate_purchase_order", "WRITE: run and record validation again (price, MRP, MOQ, MOV, GST, totals, contract "
         "price). Only when the user asks to validate; the latest result is already in the list and get tools.",
         PoId, "buyer", True, lambda p, a: _one_po(p, a.po_id, lambda i: routes.validate(i, p))),
    Tool("search_contracts", "Search supplier contracts; returns clauses, each labelled with its supplier.",
         SearchContracts, "viewer", False, lambda p, a: _search(p, a)),
    Tool("resolve_supplier", "Match a messy supplier name to a supplier in master data.", SupplierName, "viewer", False,
         lambda p, a: _w(routes_ops.resolve_supplier(routes_ops.ResolveIn(name=a.name), p))),
    Tool("get_supplier_scorecard", "Validation and workflow history summary for a supplier.", SupplierId, "viewer", False,
         lambda p, a: _scorecard(p, a.supplier_id)),
    Tool("request_approval", "WRITE: submit a VALIDATED order for human approval, even if its validation found errors. "
         "Does not approve anything.", PoId, "buyer", True,
         lambda p, a: _one_po(p, a.po_id, lambda i: routes_ops.submit(i, p))),
]}


async def _explain(p: Principal, ref: str) -> dict:
    return _dump(await routes_ops.explain(await _po_id(p, ref), None, p))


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