"""One read-only endpoint that powers the dashboard. Everything is computed in SQL inside the tenant
transaction (RLS applies), so a viewer sees only their own organisation's numbers."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.auth import Principal, require
from app.db import tenant_tx

router = APIRouter(prefix="/v1")

# latest validation per PO, used by most queries
_LATEST = ("(SELECT DISTINCT ON (po_id) po_id, passed, findings FROM validation_runs "
           "ORDER BY po_id, created_at DESC, id) lv")


def _f(x):
    return float(x) if x is not None else 0.0


@router.get("/dashboard")
async def dashboard(weeks: int = 12, p: Principal = Depends(require("viewer"))):
    weeks = max(1, min(weeks, 52))
    async with tenant_tx(p.org_id) as conn:
        q = lambda sql, **kw: conn.execute(text(sql), kw)  # noqa: E731

        states = {r.state: r.n for r in (await q(
            "SELECT state, count(*) n FROM workflows WHERE subject_type='purchase_order' GROUP BY state")).all()}

        # ---- outcome by whether validation found errors (the core value story)
        rows = (await q(f"""
            SELECT w.state, (NOT lv.passed) AS flagged, count(*) n, COALESCE(sum(po.total),0) value
            FROM purchase_orders po
            JOIN workflows w ON w.subject_id = po.id AND w.org_id = po.org_id
            LEFT JOIN {_LATEST} ON lv.po_id = po.id
            GROUP BY 1, 2""")).all()
        clean = dict(n=0, approved=0, rejected=0, open=0)
        flagged = dict(n=0, approved_override=0, rejected=0, open=0)
        prevented = 0.0
        approved_value = 0.0
        at_risk_value = 0.0   # flagged POs a human approved anyway (override)
        done = ("APPROVED", "EXECUTING", "COMPLETED")
        for r in rows:
            bucket = flagged if r.flagged else clean
            bucket["n"] += r.n
            if r.state in done:
                bucket["approved_override" if r.flagged else "approved"] += r.n
                approved_value += _f(r.value)
                if r.flagged:
                    at_risk_value += _f(r.value)
            elif r.state == "REJECTED":
                bucket["rejected"] += r.n
                if r.flagged:
                    prevented += _f(r.value)
            else:
                bucket["open"] += r.n

        # ---- findings by code (latest validation per PO), split by severity
        fin = (await q(f"""
            SELECT f->>'code' code, f->>'severity' sev, count(DISTINCT lv.po_id) n
            FROM {_LATEST}, jsonb_array_elements(lv.findings) f GROUP BY 1, 2 ORDER BY n DESC""")).all()

        # ---- weekly trend
        trend = (await q("""
            WITH wk AS (SELECT generate_series(date_trunc('week', now()) - make_interval(weeks => :w - 1),
                                               date_trunc('week', now()), interval '1 week') AS week)
            SELECT wk.week::date AS week,
              count(po.id) FILTER (WHERE true) AS created,
              count(po.id) FILTER (WHERE w.state IN ('APPROVED','EXECUTING','COMPLETED')) AS approved,
              count(po.id) FILTER (WHERE w.state = 'REJECTED') AS rejected,
              count(po.id) FILTER (WHERE lv.passed IS FALSE) AS flagged
            FROM wk
            LEFT JOIN purchase_orders po ON date_trunc('week', po.created_at) = wk.week
            LEFT JOIN workflows w ON w.subject_id = po.id AND w.org_id = po.org_id
            LEFT JOIN (SELECT DISTINCT ON (po_id) po_id, passed FROM validation_runs
                       ORDER BY po_id, created_at DESC, id) lv ON lv.po_id = po.id
            GROUP BY wk.week ORDER BY wk.week""", w=weeks)).all()

        # ---- suppliers
        sup = (await q(f"""
            SELECT s.name, s.id::text id, count(po.id) n, COALESCE(sum(po.total),0) value,
              count(*) FILTER (WHERE lv.passed IS FALSE) flagged,
              count(*) FILTER (WHERE w.state = 'REJECTED') rejected,
              COALESCE(sum(po.total) FILTER (WHERE w.state IN ('APPROVED','EXECUTING','COMPLETED')),0) approved_value
            FROM suppliers s
            LEFT JOIN purchase_orders po ON po.supplier_id = s.id
            LEFT JOIN workflows w ON w.subject_id = po.id AND w.org_id = po.org_id
            LEFT JOIN {_LATEST} ON lv.po_id = po.id
            GROUP BY s.id, s.name HAVING count(po.id) > 0 ORDER BY count(*) FILTER (WHERE lv.passed IS FALSE) DESC, s.name
            LIMIT 12""")).all()
        top_issue = {r.sid: r.code for r in (await q(f"""
            SELECT DISTINCT ON (po.supplier_id) po.supplier_id::text sid, f->>'code' code
            FROM purchase_orders po JOIN {_LATEST} ON lv.po_id = po.id, jsonb_array_elements(lv.findings) f
            GROUP BY po.supplier_id, f->>'code' ORDER BY po.supplier_id, count(*) DESC""")).all()}

        # ---- approvals: speed, overrides, load per approver
        appr = (await q("""
            SELECT count(*) FILTER (WHERE decision IS NOT NULL) decided,
                   count(*) FILTER (WHERE decision IS NULL) pending,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM decided_at - created_at) / 3600)
                       FILTER (WHERE decision IS NOT NULL) median_h,
                   COALESCE(extract(epoch FROM now() - min(created_at) FILTER (WHERE decision IS NULL)) / 3600, 0) oldest_h
            FROM approvals""")).first()
        by_user = (await q("""
            SELECT u.name, count(*) FILTER (WHERE a.decision='approved') approved,
                   count(*) FILTER (WHERE a.decision='rejected') rejected
            FROM approvals a JOIN users u ON u.id = a.decided_by WHERE a.decision IS NOT NULL
            GROUP BY u.name ORDER BY count(*) DESC LIMIT 6""")).all()

        # ---- extraction (text vs scanned), human corrections
        ex = (await q("""
            SELECT (extractor LIKE '%ocr%' OR extractor LIKE '%vision%') AS scanned, route, count(*) n,
                   avg(confidence) conf, count(*) FILTER (WHERE corrections IS NOT NULL AND corrections <> '{}'::jsonb) corrected,
                   count(*) FILTER (WHERE po_id IS NOT NULL) confirmed
            FROM extractions GROUP BY 1, 2""")).all()

        # ---- ERP delivery
        ob = {r.status: r.n for r in (await q("SELECT status, count(*) n FROM outbox GROUP BY status")).all()}
        retried = (await q("SELECT count(*) FROM outbox WHERE attempts > 1")).scalar_one()

        sh = (await q("SELECT count(*) n, count(*) FILTER (WHERE (human_decision='approve') = (system_recommendation='approve')) agree "
                      "FROM shadow_decisions")).first()
        totals = (await q("SELECT count(*) n, COALESCE(sum(total),0) v FROM purchase_orders")).first()

    n_decided_appr = appr.decided or 0
    flagged_total = flagged["n"]
    return dict(
        totals=dict(pos=totals.n, value=_f(totals.v), approved_value=approved_value,
                    prevented_value=prevented, override_risk_value=at_risk_value),
        states=states,
        quality=dict(clean=clean, flagged=flagged,
                     first_pass_rate=round(clean["n"] / (clean["n"] + flagged_total), 4) if totals.n else None,
                     override_rate=round(flagged["approved_override"] / max(flagged_total - flagged["open"], 1), 4)),
        findings=[dict(code=r.code, severity=r.sev, pos=r.n) for r in fin],
        trend=[dict(week=str(r.week), created=r.created, approved=r.approved, rejected=r.rejected, flagged=r.flagged) for r in trend],
        suppliers=[dict(id=r.id, name=r.name, pos=r.n, value=_f(r.value), flagged=r.flagged, rejected=r.rejected,
                        approved_value=_f(r.approved_value), top_issue=top_issue.get(r.id)) for r in sup],
        approvals=dict(decided=n_decided_appr, pending=appr.pending, median_hours=round(_f(appr.median_h), 1),
                       oldest_pending_hours=round(_f(appr.oldest_h), 1),
                       by_approver=[dict(name=r.name, approved=r.approved, rejected=r.rejected) for r in by_user]),
        extraction=[dict(scanned=bool(r.scanned), route=r.route, n=r.n, mean_confidence=round(_f(r.conf), 3),
                         corrected=r.corrected, confirmed=r.confirmed) for r in ex],
        erp=dict(sent=ob.get("sent", 0), pending=ob.get("pending", 0), dead=ob.get("dead", 0), retried=retried),
        shadow=dict(n=sh.n, agreement=round(sh.agree / sh.n, 4) if sh.n else None),
    )
