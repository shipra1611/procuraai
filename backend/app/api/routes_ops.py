"""Approval workflow, explainability, shadow mode, entity resolution."""
from __future__ import annotations

import json
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.api.routes import POOut, ValidationOut, _load_po
from app.auth import Principal, require
from app.db import tenant_tx
from app.resolution.matcher import Matcher
from app.workflow import service as wf
from app.workflow.state_machine import State

router = APIRouter(prefix="/v1")


async def _latest_validation(conn, po_id: UUID):
    return (await conn.execute(text(
        "SELECT passed, findings FROM validation_runs WHERE po_id=:i ORDER BY created_at DESC, id LIMIT 1"),
        {"i": po_id})).first()


def _out(h, state: str, v=None) -> POOut:
    return POOut(id=h.id, po_number=h.po_number, supplier_id=h.supplier_id, state=state, stated_total=h.total,
                 latest_validation=ValidationOut(passed=v.passed, findings=v.findings) if v else None)


@router.get("/purchase-orders", response_model=list[POOut])
async def list_pos(state: str | None = None, limit: int = 100, p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        rows = (await conn.execute(text(
            "SELECT po.*, w.state FROM purchase_orders po JOIN workflows w ON w.subject_id = po.id AND w.org_id = po.org_id "
            "WHERE (CAST(:s AS text) IS NULL OR w.state = :s) ORDER BY po.created_at DESC LIMIT :l"),
            {"s": state, "l": min(limit, 500)})).all()
        latest = {v.po_id: v for v in (await conn.execute(text(
            "SELECT DISTINCT ON (po_id) po_id, passed, findings FROM validation_runs WHERE po_id = ANY(:ids) "
            "ORDER BY po_id, created_at DESC, id"), {"ids": [r.id for r in rows]})).all()}
    return [_out(r, r.state, latest.get(r.id)) for r in rows]


@router.post("/purchase-orders/{po_id}/submit", response_model=POOut)
async def submit(po_id: UUID, p: Principal = Depends(require("buyer"))):
    async with tenant_tx(p.org_id) as conn:
        h = await _load_po(conn, po_id)
        if State(h.state) != State.VALIDATED:
            raise HTTPException(409, f"PO must be VALIDATED to submit (is {h.state})")
        wid = (await conn.execute(text("SELECT id FROM workflows WHERE subject_id=:s"), {"s": po_id})).scalar_one()
        await conn.execute(text(
            "INSERT INTO approvals(org_id, workflow_id, requested_by) VALUES (CAST(:o AS uuid), :w, :u)"),
            {"o": str(p.org_id), "w": wid, "u": p.user_id})
        await wf.transition(conn, p.org_id, po_id, State.PENDING_APPROVAL, p.user_id)
        v = await _latest_validation(conn, po_id)
    return _out(h, State.PENDING_APPROVAL.value, v)


class DecisionIn(BaseModel):
    reason: str | None = Field(default=None, max_length=1000)


async def _decide(po_id: UUID, p: Principal, approve: bool, reason: str | None) -> POOut:
    async with tenant_tx(p.org_id) as conn:
        await conn.execute(text("SELECT 1 FROM workflows WHERE subject_id=:s FOR UPDATE"), {"s": po_id})
        h = await _load_po(conn, po_id)
        if State(h.state) != State.PENDING_APPROVAL:
            raise HTTPException(409, f"PO is not pending approval (is {h.state})")
        v = await _latest_validation(conn, po_id)
        if approve and v is not None and not v.passed and not (reason and reason.strip()):
            raise HTTPException(422, "override reason required: latest validation has errors")
        ap = (await conn.execute(text(
            "SELECT a.id, a.requested_by FROM approvals a JOIN workflows w ON w.id = a.workflow_id "
            "WHERE w.subject_id=:s AND a.decision IS NULL ORDER BY a.created_at DESC LIMIT 1 FOR UPDATE OF a"),
            {"s": po_id})).first()
        if ap is None:
            raise HTTPException(409, "no pending approval request")
        if ap.requested_by == p.user_id:
            raise HTTPException(403, "four-eyes rule: the requester cannot decide their own request")
        try:
            async with conn.begin_nested():
                await conn.execute(text(
                    "UPDATE approvals SET decided_by=:u, decision=:d, reason=:r, decided_at=now() WHERE id=:i"),
                    {"u": p.user_id, "d": "approved" if approve else "rejected", "r": reason, "i": ap.id})
        except IntegrityError:
            raise HTTPException(403, "four-eyes rule violated")
        target = State.APPROVED if approve else State.REJECTED
        await wf.transition(conn, p.org_id, po_id, target, p.user_id,
                            {"reason": reason, "override": bool(approve and v is not None and not v.passed)})
        if approve:  # transactional outbox: the approval and the intent to execute commit together
            await conn.execute(text(
                "INSERT INTO outbox(org_id, topic, payload, idempotency_key) "
                "VALUES (CAST(:o AS uuid), 'erp.create_po', CAST(:p AS jsonb), :k)"),
                {"o": str(p.org_id), "k": f"po:{po_id}:erp.create_po",
                 "p": json.dumps({"po_id": str(po_id), "po_number": h.po_number, "total": str(h.total)})})
    return _out(h, target.value, v)


@router.post("/purchase-orders/{po_id}/approve", response_model=POOut)
async def approve(po_id: UUID, body: DecisionIn = DecisionIn(), p: Principal = Depends(require("approver"))):
    return await _decide(po_id, p, True, body.reason)


@router.post("/purchase-orders/{po_id}/reject", response_model=POOut)
async def reject(po_id: UUID, body: DecisionIn = DecisionIn(), p: Principal = Depends(require("approver"))):
    return await _decide(po_id, p, False, body.reason)


@router.post("/purchase-orders/{po_id}/cancel", response_model=POOut)
async def cancel(po_id: UUID, p: Principal = Depends(require("buyer"))):
    async with tenant_tx(p.org_id) as conn:
        h = await _load_po(conn, po_id)
        await wf.transition(conn, p.org_id, po_id, State.CANCELLED, p.user_id)
    return _out(h, State.CANCELLED.value)


@router.get("/approvals/pending")
async def pending(p: Principal = Depends(require("approver"))):
    async with tenant_tx(p.org_id) as conn:
        rows = (await conn.execute(text(
            "SELECT po.id, po.po_number, po.total, a.requested_by, a.created_at, "
            "(SELECT v.findings FROM validation_runs v WHERE v.po_id = po.id ORDER BY v.created_at DESC LIMIT 1) AS findings "
            "FROM approvals a JOIN workflows w ON w.id = a.workflow_id "
            "JOIN purchase_orders po ON po.id = w.subject_id AND po.org_id = w.org_id "
            "WHERE a.decision IS NULL AND w.state = 'PENDING_APPROVAL' ORDER BY a.created_at"))).all()
    return [dict(po_id=str(r.id), po_number=r.po_number, total=str(r.total), requested_by=str(r.requested_by),
                 requested_at=r.created_at.isoformat(),
                 error_count=sum(1 for f in (r.findings or []) if f["severity"] == "error"),
                 codes=sorted({f["code"] for f in (r.findings or [])})) for r in rows]


# ---------------- explainability: "why was this PO approved?"
@router.get("/purchase-orders/{po_id}/explain")
async def explain(po_id: UUID, as_of: datetime | None = None, p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        h = await _load_po(conn, po_id)
        cut = as_of
        ev = (await conn.execute(text(
            "SELECT e.created_at, e.from_state, e.to_state, e.actor_id, e.payload FROM workflow_events e "
            "JOIN workflows w ON w.id = e.workflow_id WHERE w.subject_id=:s "
            "AND (CAST(:t AS timestamptz) IS NULL OR e.created_at <= :t) ORDER BY e.id"), {"s": po_id, "t": cut})).all()
        vr = (await conn.execute(text(
            "SELECT created_at, passed, findings, created_by FROM validation_runs WHERE po_id=:s "
            "AND (CAST(:t AS timestamptz) IS NULL OR created_at <= :t) ORDER BY created_at"), {"s": po_id, "t": cut})).all()
        ap = (await conn.execute(text(
            "SELECT a.created_at, a.decided_at, a.requested_by, a.decided_by, a.decision, a.reason FROM approvals a "
            "JOIN workflows w ON w.id = a.workflow_id WHERE w.subject_id=:s "
            "AND (CAST(:t AS timestamptz) IS NULL OR a.created_at <= :t) ORDER BY a.created_at"), {"s": po_id, "t": cut})).all()
    tl = []
    for e in ev:
        tl.append(dict(at=e.created_at, kind="state", actor=str(e.actor_id) if e.actor_id else "system",
                       summary=f"{e.from_state or 'created'} -> {e.to_state}", detail=e.payload))
    for v in vr:
        errs = [f for f in v.findings if f["severity"] == "error"]
        tl.append(dict(at=v.created_at, kind="validation", actor=str(v.created_by) if v.created_by else "system",
                       summary=("validation passed" if v.passed else f"validation found {len(errs)} error(s): "
                                + ", ".join(sorted({f['code'] for f in errs}))), detail=dict(findings=v.findings)))
    for a in ap:
        tl.append(dict(at=a.created_at, kind="approval_requested", actor=str(a.requested_by),
                       summary="approval requested", detail={}))
        if a.decided_at and (cut is None or a.decided_at <= cut):
            tl.append(dict(at=a.decided_at, kind="approval_decision", actor=str(a.decided_by),
                           summary=f"{a.decision}" + (f" - reason: {a.reason}" if a.reason else ""), detail={}))
    tl.sort(key=lambda x: x["at"])
    last = ap[-1] if ap else None
    why = "No approval decision recorded."
    if last and last.decision:
        lv = next((v for v in reversed(vr) if v.created_at <= last.decided_at), None)
        why = (f"Decision '{last.decision}' by {last.decided_by}; requester {last.requested_by} differs (four-eyes). "
               + ("Validation passed." if lv and lv.passed else
                  f"Validation had errors; override reason: {last.reason!r}." if lv else "No validation on record."))
    for t in tl:
        t["at"] = t["at"].isoformat()
    return dict(po_id=str(po_id), po_number=h.po_number, as_of=cut.isoformat() if cut else None, why=why, timeline=tl)


# ---------------- shadow mode
class ShadowIn(BaseModel):
    po_id: UUID
    human_decision: str = Field(pattern="^(approve|reject)$")
    note: str | None = None


@router.post("/shadow/decisions", status_code=201)
async def record_shadow(b: ShadowIn, p: Principal = Depends(require("buyer"))):
    async with tenant_tx(p.org_id) as conn:
        await _load_po(conn, b.po_id)
        v = await _latest_validation(conn, b.po_id)
        if v is None:
            raise HTTPException(409, "validate the PO first: no system recommendation yet")
        rec = "approve" if v.passed else "reject"
        try:
            async with conn.begin_nested():
                await conn.execute(text(
                    "INSERT INTO shadow_decisions(org_id, po_id, human_decision, system_recommendation, note, recorded_by) "
                    "VALUES (CAST(:o AS uuid), :po, :h, :s, :n, :u)"),
                    {"o": str(p.org_id), "po": b.po_id, "h": b.human_decision, "s": rec, "n": b.note, "u": p.user_id})
        except IntegrityError:
            raise HTTPException(409, "decision already recorded for this PO")
    return dict(system_recommendation=rec, agrees=rec == b.human_decision)


@router.get("/shadow/report")
async def shadow_report(p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        rows = (await conn.execute(text(
            "SELECT s.human_decision, s.system_recommendation, po.po_number, s.note, "
            "(SELECT v.findings FROM validation_runs v WHERE v.po_id = po.id ORDER BY v.created_at DESC LIMIT 1) AS findings "
            "FROM shadow_decisions s JOIN purchase_orders po ON po.id = s.po_id AND po.org_id = s.org_id"))).all()
    cm = {"human_approve__system_approve": 0, "human_approve__system_reject": 0,
          "human_reject__system_approve": 0, "human_reject__system_reject": 0}
    dis = []
    for r in rows:
        cm[f"human_{r.human_decision}__system_{r.system_recommendation}"] += 1
        if r.human_decision != r.system_recommendation:
            dis.append(dict(po_number=r.po_number, human=r.human_decision, system=r.system_recommendation,
                            codes=sorted({f["code"] for f in (r.findings or [])}), note=r.note))
    n = len(rows)
    agree = cm["human_approve__system_approve"] + cm["human_reject__system_reject"]
    return dict(n=n, agreement_rate=round(agree / n, 4) if n else None, confusion=cm, disagreements=dis,
                missed_by_system=cm["human_reject__system_approve"],       # humans caught, system would pass
                over_flagged_by_system=cm["human_approve__system_reject"])  # system would block, humans approved


# ---------------- entity resolution
class ResolveIn(BaseModel):
    name: str = Field(min_length=1)


@router.post("/resolve/supplier")
async def resolve_supplier(b: ResolveIn, p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        rows = (await conn.execute(text("SELECT id, name FROM suppliers"))).all()
    m = Matcher({str(r.id): r.name for r in rows})
    best = m.resolve(b.name)
    return dict(resolved=best.key if best else None, candidates=[dict(id=c.key, name=c.name, score=round(c.score, 3))
                                                                 for c in m.rank(b.name, 3)])


# ---------------- supplier scorecard (from validation + workflow history)
@router.get("/suppliers/{supplier_id}/scorecard")
async def scorecard(supplier_id: UUID, p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        sup = (await conn.execute(text("SELECT name, state, mov FROM suppliers WHERE id=:i"), {"i": supplier_id})).first()
        if not sup:
            raise HTTPException(404, "supplier not found")
        rows = (await conn.execute(text(
            "SELECT po.id, po.total, w.state, "
            "(SELECT v.passed FROM validation_runs v WHERE v.po_id = po.id ORDER BY v.created_at DESC LIMIT 1) AS passed, "
            "(SELECT v.findings FROM validation_runs v WHERE v.po_id = po.id ORDER BY v.created_at DESC LIMIT 1) AS findings "
            "FROM purchase_orders po JOIN workflows w ON w.subject_id = po.id AND w.org_id = po.org_id "
            "WHERE po.supplier_id=:s"), {"s": supplier_id})).all()
    validated = [r for r in rows if r.passed is not None]
    codes: dict[str, int] = {}
    for r in validated:
        for f in r.findings or []:
            if f["severity"] == "error":
                codes[f["code"]] = codes.get(f["code"], 0) + 1
    by_state: dict[str, int] = {}
    for r in rows:
        by_state[r.state] = by_state.get(r.state, 0) + 1
    return dict(supplier=sup.name, n_pos=len(rows), n_validated=len(validated),
                clean_rate=round(sum(1 for r in validated if r.passed) / len(validated), 4) if validated else None,
                top_error_codes=sorted(codes.items(), key=lambda kv: -kv[1])[:5], by_state=by_state,
                total_value=str(sum((r.total for r in rows), 0)))
