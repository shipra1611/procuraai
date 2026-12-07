# Architecture

Modular monolith (FastAPI, async) + one outbox worker. Postgres is the system of record.

```
PDF upload -> text layer? parse (PyMuPDF row clustering)
              no text layer (scan)? OCR (preprocess -> Tesseract TSV -> row clustering -> format-aware repair) -> same parser
   -> [LLM fallback (text, or page images for scans) only if it scores higher]
   -> calibrated confidence -> route: auto | review | reject
   -> human confirms/corrects (diff stored as a new eval case) -> PO (DRAFT)
   -> rules engine (deterministic) <- master data + human-approved contract prices
   -> workflow: DRAFT -> VALIDATED -> PENDING_APPROVAL -> APPROVED -> EXECUTING -> COMPLETED
   -> outbox (same transaction as the approval) -> worker -> ERP adapter (idempotency key)

Contracts: chunk (contextual headers) -> BM25 + embeddings -> RRF -> rerank -> cited answer
           -> price/terms proposals with verbatim evidence -> a different human approves -> enforced
```

## Key decisions
| Decision | Why | Rejected |
|---|---|---|
| RLS in Postgres, FORCE, fail-closed | A missed `WHERE org_id` cannot leak data | App-layer filtering only |
| Composite FKs `(org_id, id)` | A row in tenant A cannot reference tenant B | Plain FKs + app checks |
| Rules as pure `Decimal` functions | Reproducible, testable, explainable | LLM-judged validation |
| Contracts compiled to typed rules, human-approved | LLM proposes, code enforces | Pure RAG on every PO |
| Transactional outbox + idempotency keys | No duplicate external effects on retry | Calling the ERP inline |
| Outbox poller with `SKIP LOCKED` leases | One fewer moving part than Celery + Redis; tested with 6 concurrent workers | Celery/Redis |
| Four-eyes as DB CHECK + app check | Holds even if app code is wrong | App check only |
| One tool registry for agent and MCP | One place for role gates, timeouts, budgets | Separate tool sets |
| Single agent over typed tools | Measurable; no multi-agent until a failure justifies it | Supervisor + sub-agents |
| Calibrated routing instead of trusting model confidence | 90% auto at 100% precision on the synthetic held-out split | Raw scores |

## Tenant model
App role `procura_app` is NOSUPERUSER/NOBYPASSRLS. Each request sets `app.current_org` with `set_config(..., true)` inside its transaction. Unset means zero rows. Roles: viewer < buyer < approver < admin.

## Agent and MCP safety
- Tools are role-gated and tenant-scoped; write tools are off unless explicitly enabled; **no approve tool exists**.
- Tool results and document text are wrapped as untrusted data. Step and tool budgets, per-call timeouts.
- Every run and tool call is persisted (`agent_runs`, `agent_tool_calls`). A test feeds injected instructions through tool results and asserts no approval or state change happens.

## Observability
`app/obs.py` emits spans as JSON logs; Langfuse is optional.

## Scanned documents
- `extraction/ocr.py`: detect image-only PDFs, render at 300 dpi, denoise (median), flatten uneven lighting, Otsu threshold, deskew, run `tesseract --psm 6 tsv`, cluster words into rows.
- OCR confusions that have a known format are repaired deterministically: SKU digits, Indian/western amount grouping, state codes. Digits inside amounts are never guessed; the calibrator's arithmetic features (line tax, sums, totals) catch those.
- `check_skus` repairs a one-character SKU slip only when exactly one product-master SKU matches (OCR doubles characters), and a SKU the master does not know can never be auto-accepted.
- Scans have their own calibrator trained on simulated scans. With the measured accuracy no threshold reached 99% precision, so scans are always reviewed by a person; the UI says so.
- Optional vision fallback sends page images to a vision-capable model and is accepted only if it scores higher under the same calibrator. Unit-tested with a scripted model; not measured.
