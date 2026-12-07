"""Document intake: PO extraction (with routing + human confirmation) and contract RAG + rule proposals."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from uuid import UUID

import pymupdf
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.ai.llm import get_embedder, get_llm
from app.api.routes import POIn, POOut, create_po_tx
from app.auth import Principal, require
from app.blobs import get_blobstore
from app.db import tenant_tx
from app.extraction.pipeline import ExtractionPipeline
from app.rag.compile import compile_contract, compile_with_llm, verify_evidence
from app.rag.pgstore import PgIndex
from app.rag.retrieval import chunk_document, retrieve, verify_citations
from app.resolution.matcher import Matcher
from app.workflow import service as wf
from app.workflow.state_machine import State

router = APIRouter(prefix="/v1")
MAX_BYTES = 10 * 1024 * 1024


async def _read(file: UploadFile) -> bytes:
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "file too large (10 MB max)")
    return data


async def _store_document(conn, p: Principal, kind: str, filename: str, data: bytes) -> tuple[UUID, bool]:
    sha = hashlib.sha256(data).hexdigest()
    key = f"{p.org_id}/{sha}"
    get_blobstore().put(key, data)
    try:
        async with conn.begin_nested():
            did = (await conn.execute(text(
                "INSERT INTO documents(org_id, kind, filename, storage_key, sha256, status) "
                "VALUES (CAST(:o AS uuid), :k, :f, :s, :h, 'processing') RETURNING id"),
                {"o": str(p.org_id), "k": kind, "f": filename[:200], "s": key, "h": sha})).scalar_one()
        return did, True
    except IntegrityError:
        did = (await conn.execute(text("SELECT id FROM documents WHERE sha256=:h ORDER BY version DESC LIMIT 1"),
                                  {"h": sha})).scalar_one()
        return did, False


# ------------------------------------------------------------------ PO extraction
class ExtractionOut(BaseModel):
    id: UUID
    route: str
    confidence: float
    extractor: str
    po: dict
    supplier: dict | None = None
    po_id: UUID | None = None


@router.post("/extractions", response_model=ExtractionOut, status_code=201)
async def create_extraction(file: UploadFile = File(...), p: Principal = Depends(require("buyer"))):
    data = await _read(file)
    if not data.startswith(b"%PDF"):
        raise HTTPException(415, "only PDF purchase orders are supported")
    async with tenant_tx(p.org_id) as conn:
        sups = (await conn.execute(text("SELECT id, name FROM suppliers"))).all()
        skus = {r.sku for r in (await conn.execute(text("SELECT sku FROM products"))).all()}
    matcher = Matcher({str(s.id): s.name for s in sups})
    res = await ExtractionPipeline(llm=get_llm()).extract(data, matcher, known_skus=skus)
    best = matcher.resolve(res.po.supplier_name) if res.po.supplier_name else None
    async with tenant_tx(p.org_id) as conn:
        did, new = await _store_document(conn, p, "purchase_order", file.filename or "po.pdf", data)
        if not new:
            ex = (await conn.execute(text("SELECT id FROM extractions WHERE document_id=:d LIMIT 1"), {"d": did})).first()
            if ex:
                raise HTTPException(409, f"duplicate document; existing extraction {ex.id}")
        eid = (await conn.execute(text(
            "INSERT INTO extractions(org_id, document_id, extractor, extracted, field_confidence, confidence, route, "
            "supplier_id, created_by) VALUES (CAST(:o AS uuid), :d, :x, CAST(:e AS jsonb), CAST(:f AS jsonb), :c, :r, "
            "CAST(:s AS uuid), :u) RETURNING id"),
            {"o": str(p.org_id), "d": did, "x": res.extractor, "e": res.po.model_dump_json(),
             "f": json.dumps(res.po.field_confidence), "c": res.confidence, "r": res.route,
             "s": best.key if best else None, "u": p.user_id})).scalar_one()
        await conn.execute(text("UPDATE documents SET status='indexed' WHERE id=:d"), {"d": did})
        await wf.audit(conn, p.org_id, p.user_id, "user", "extraction.create", f"extraction:{eid}",
                       dict(route=res.route, confidence=res.confidence, extractor=res.extractor))
    return ExtractionOut(id=eid, route=res.route, confidence=res.confidence, extractor=res.extractor,
                         po=json.loads(res.po.model_dump_json()),
                         supplier=dict(id=best.key, name=best.name, score=round(best.score, 3)) if best else None)


@router.get("/extractions/{eid}", response_model=ExtractionOut)
async def get_extraction(eid: UUID, p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        r = (await conn.execute(text(
            "SELECT e.*, s.name AS sname FROM extractions e LEFT JOIN suppliers s ON s.id = e.supplier_id "
            "WHERE e.id=:i"), {"i": eid})).first()
    if not r:
        raise HTTPException(404, "extraction not found")
    return ExtractionOut(id=r.id, route=r.route, confidence=float(r.confidence), extractor=r.extractor, po=r.extracted,
                         supplier=dict(id=str(r.supplier_id), name=r.sname) if r.supplier_id else None, po_id=r.po_id)


def _diff(extracted: dict, confirmed: dict) -> dict:
    out = {}
    for k in ("po_number", "buyer_state", "tax_type"):
        if str(extracted.get(k)) != str(confirmed.get(k)):
            out[k] = dict(extracted=extracted.get(k), confirmed=confirmed.get(k))
    for k_ex, k_cf in (("subtotal", "stated_subtotal"), ("tax", "stated_tax"), ("total", "stated_total")):
        a, b = extracted.get(k_ex), confirmed.get(k_cf)
        if a is None or b is None or Decimal(str(a)) != Decimal(str(b)):
            out[k_cf] = dict(extracted=a, confirmed=b)
    ex_lines = [(l["sku"], l["qty"], str(l["unit_price"]), str(l["gst_rate"]), str(l["tax_amount"]))
                for l in extracted.get("lines", [])]
    cf_lines = [(l["sku"], l["qty"], str(l["unit_price"]), str(l["gst_rate"]), str(l["tax_amount"]))
                for l in confirmed.get("lines", [])]
    norm = lambda ls: [(a, int(b), str(Decimal(c)), str(Decimal(d)), str(Decimal(e))) for a, b, c, d, e in ls
                       if None not in (a, b, c, d, e) and "None" not in (c, d, e)]
    try:
        if norm(ex_lines) != norm(cf_lines):
            out["lines"] = dict(extracted=ex_lines, confirmed=cf_lines)
    except Exception:
        out["lines"] = dict(extracted=ex_lines, confirmed=cf_lines)
    return out


@router.post("/extractions/{eid}/confirm", response_model=POOut, status_code=201)
async def confirm_extraction(eid: UUID, body: POIn, p: Principal = Depends(require("buyer"))):
    """A human confirms (and may correct) the extraction. The PO is created from the confirmed values;
    the diff against what the extractor produced is stored: it becomes a new eval case."""
    async with tenant_tx(p.org_id) as conn:
        ex = (await conn.execute(text("SELECT id, extracted, po_id, supplier_id FROM extractions WHERE id=:i FOR UPDATE"),
                                 {"i": eid})).first()
        if not ex:
            raise HTTPException(404, "extraction not found")
        if ex.po_id:
            raise HTTPException(409, "extraction already confirmed")
        po_id = await create_po_tx(conn, p, body)
        diff = _diff(ex.extracted, json.loads(body.model_dump_json()))
        if str(ex.supplier_id) != str(body.supplier_id):
            diff["supplier_id"] = dict(extracted=str(ex.supplier_id) if ex.supplier_id else None,
                                       confirmed=str(body.supplier_id))
        await conn.execute(text("UPDATE extractions SET po_id=:po, corrections=CAST(:c AS jsonb) WHERE id=:i"),
                           {"po": po_id, "c": json.dumps(diff), "i": eid})
        await wf.audit(conn, p.org_id, p.user_id, "user", "extraction.confirm", f"extraction:{eid}",
                       dict(po_id=str(po_id), corrected_fields=sorted(diff)))
    return POOut(id=po_id, po_number=body.po_number, supplier_id=body.supplier_id, state=State.DRAFT.value,
                 stated_total=body.stated_total)


# ------------------------------------------------------------------ contracts + RAG
def _text_of(data: bytes, filename: str) -> str:
    if data.startswith(b"%PDF"):
        doc = pymupdf.open(stream=data, filetype="pdf")
        return "\n".join(pg.get_text() for pg in doc)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(415, "contract must be a PDF or UTF-8 text")


@router.post("/contracts", status_code=201)
async def upload_contract(supplier_id: UUID = Form(...), file: UploadFile = File(...),
                          p: Principal = Depends(require("buyer"))):
    data = await _read(file)
    txt = _text_of(data, file.filename or "")
    async with tenant_tx(p.org_id) as conn:
        sup = (await conn.execute(text("SELECT name FROM suppliers WHERE id=:i"), {"i": supplier_id})).first()
        if not sup:
            raise HTTPException(404, "supplier not found")
        did, new = await _store_document(conn, p, "contract", file.filename or "contract", data)
        if not new:
            raise HTTPException(409, "this contract document is already uploaded")
        chunks = chunk_document(str(did), txt, dict(doc_title=f"Contract with {sup.name}", supplier_id=str(supplier_id),
                                                   filename=file.filename))
        if not chunks:
            raise HTTPException(422, "no structured sections found in the contract")
        await PgIndex(conn, p.org_id, get_embedder()).add_document(did, chunks)
        llm = get_llm()
        prop = await compile_with_llm(llm, txt) if llm else verify_evidence(txt, compile_contract(txt))
        pid = (await conn.execute(text(
            "INSERT INTO contract_rule_proposals(org_id, supplier_id, document_id, prices, payment_terms, proposed_by) "
            "VALUES (CAST(:o AS uuid), :s, :d, CAST(:pr AS jsonb), :pt, :u) RETURNING id"),
            {"o": str(p.org_id), "s": supplier_id, "d": did, "pr": json.dumps(prop["prices"]),
             "pt": prop.get("payment_terms"), "u": p.user_id})).scalar_one()
        await conn.execute(text("UPDATE documents SET status='indexed' WHERE id=:d"), {"d": did})
        await wf.audit(conn, p.org_id, p.user_id, "user", "contract.upload", f"document:{did}",
                       dict(chunks=len(chunks), proposed_prices=len(prop["prices"])))
    return dict(document_id=str(did), chunks=len(chunks), proposal_id=str(pid),
                proposed_prices=len(prop["prices"]), unverified_prices=len(prop.get("rejected", [])))


@router.get("/contracts/search")
async def search_contracts(q: str, supplier_id: UUID | None = None, k: int = 5, mode: str = "hybrid+rerank",
                           p: Principal = Depends(require("viewer"))):
    if mode not in {"bm25", "dense", "hybrid", "hybrid+rerank"}:
        raise HTTPException(422, "bad mode")
    async with tenant_tx(p.org_id) as conn:
        filt, detected = None, None
        if supplier_id is None:  # query understanding: which supplier is the question about?
            sups = (await conn.execute(text("SELECT id, name FROM suppliers"))).all()
            if sups:
                top = Matcher({str(s.id): s.name for s in sups}).rank(q, 1)[0]
                if top.score >= 0.25:
                    detected = top
                    supplier_id = UUID(top.key)
        if supplier_id:
            filt = [r.id for r in (await conn.execute(text(
                "SELECT id FROM documents WHERE kind='contract' AND id IN "
                "(SELECT document_id FROM document_chunks WHERE metadata->>'supplier_id' = :s)"),
                {"s": str(supplier_id)})).all()]
            if not filt:
                filt = None if detected else []
        idx = PgIndex(conn, p.org_id, get_embedder())
        hits = await retrieve(idx, q, min(k, 20), mode, filt) if filt != [] else []
    answer = hits[0].text if hits else None
    cites = [h.id for h in hits[:1]]
    return dict(query=q, filtered_supplier=str(supplier_id) if supplier_id else None, mode=mode,
                hits=[dict(chunk_id=h.id, document_id=h.doc_id, section=h.section, text=h.text,
                           supplier_id=h.meta.get("supplier_id")) for h in hits],
                answer=answer, citations=cites,
                citation_check=verify_citations(answer or "", hits[:1]))


@router.get("/contract-proposals")
async def list_proposals(status: str = "pending", p: Principal = Depends(require("viewer"))):
    async with tenant_tx(p.org_id) as conn:
        rows = (await conn.execute(text(
            "SELECT cp.*, s.name AS sname FROM contract_rule_proposals cp JOIN suppliers s ON s.id = cp.supplier_id "
            "WHERE cp.status=:s ORDER BY cp.created_at DESC"), {"s": status})).all()
    return [dict(id=str(r.id), supplier_id=str(r.supplier_id), supplier=r.sname, status=r.status,
                 payment_terms=r.payment_terms, prices=r.prices, proposed_by=str(r.proposed_by)) for r in rows]


@router.post("/contract-proposals/{pid}/approve")
async def approve_proposal(pid: UUID, p: Principal = Depends(require("approver"))):
    async with tenant_tx(p.org_id) as conn:
        pr = (await conn.execute(text("SELECT * FROM contract_rule_proposals WHERE id=:i FOR UPDATE"), {"i": pid})).first()
        if not pr:
            raise HTTPException(404, "proposal not found")
        if pr.status != "pending":
            raise HTTPException(409, f"proposal already {pr.status}")
        if pr.proposed_by == p.user_id:
            raise HTTPException(403, "four-eyes rule: the proposer cannot approve their own proposal")
        cid = (await conn.execute(text(
            "INSERT INTO contracts(org_id, supplier_id, document_id, effective_from, payment_terms) "
            "VALUES (CAST(:o AS uuid), :s, :d, :t, :pt) RETURNING id"),
            {"o": str(p.org_id), "s": pr.supplier_id, "d": pr.document_id, "t": date.today(),
             "pt": pr.payment_terms})).scalar_one()
        applied, skipped = 0, []
        for item in pr.prices:
            prod = (await conn.execute(text("SELECT id FROM products WHERE sku=:s"), {"s": item["sku"]})).first()
            if not prod:
                skipped.append(item["sku"])
                continue
            await conn.execute(text(
                "INSERT INTO contract_prices(org_id, contract_id, product_id, price) "
                "VALUES (CAST(:o AS uuid), :c, :p, :pr) ON CONFLICT (contract_id, product_id) DO UPDATE SET price=EXCLUDED.price"),
                {"o": str(p.org_id), "c": cid, "p": prod.id, "pr": Decimal(item["price"])})
            applied += 1
        # newest contract wins: close older ones so price lookups stay unambiguous
        await conn.execute(text("UPDATE contracts SET effective_to = CURRENT_DATE - 1 WHERE supplier_id=:s AND id <> :c "
                                "AND effective_to IS NULL AND effective_from < CURRENT_DATE"), {"s": pr.supplier_id, "c": cid})
        await conn.execute(text("UPDATE contract_rule_proposals SET status='approved', decided_by=:u, decided_at=now() WHERE id=:i"),
                           {"u": p.user_id, "i": pid})
        await wf.audit(conn, p.org_id, p.user_id, "user", "contract_proposal.approve", f"proposal:{pid}",
                       dict(applied=applied, skipped_skus=skipped))
    return dict(applied=applied, skipped_skus=skipped)


@router.post("/contract-proposals/{pid}/reject")
async def reject_proposal(pid: UUID, p: Principal = Depends(require("approver"))):
    async with tenant_tx(p.org_id) as conn:
        r = await conn.execute(text(
            "UPDATE contract_rule_proposals SET status='rejected', decided_by=:u, decided_at=now() "
            "WHERE id=:i AND status='pending' AND proposed_by <> :u RETURNING id"), {"u": p.user_id, "i": pid})
        if r.first() is None:
            raise HTTPException(409, "not pending, not found, or you proposed it")
        await wf.audit(conn, p.org_id, p.user_id, "user", "contract_proposal.reject", f"proposal:{pid}")
    return {"status": "rejected"}
