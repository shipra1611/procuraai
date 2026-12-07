# Status and claims ledger

Only items marked MEASURED may be stated as results. Everything is on synthetic data unless noted.

## Built
Schema/RLS/triggers, rules engine, workflow + audit + outbox worker, auth/RBAC, extraction + calibration + routing,
contract RAG + rule proposals, entity resolution, shadow mode, explain/scorecard endpoints, tool registry, LangGraph agent,
MCP server + ERP-sim MCP server, evals + CI gates, Next.js UI with an analytics dashboard, OCR path for scanned POs, a 1000-PO demo seed, Docker, GitHub Actions.

## Claims ledger
| Claim | Evidence | Status |
|---|---|---|
| 0 cross-tenant reads/writes in DB and API tests | `tests/sql/isolation_test.sql`, `test_integration.py` (fails when tenant context is broken) | MEASURED |
| Rules engine matches gold on 500 synthetic POs | `eval_rules.py` (consistency check, not accuracy on real POs) | MEASURED |
| 20 concurrent validations of one PO -> one transition | `test_concurrent_validation_is_serialised` (fails when the lock is removed) | MEASURED |
| 6 workers, 15 approved POs -> each executed once | `test_many_concurrent_workers_exactly_one_effect_each` | MEASURED |
| ERP timeout after effect -> retried, effect once | `test_timeout_after_effect_retries_without_duplicate_effect` | MEASURED |
| Injected tool calls cannot approve or write | `test_prompt_injection_cannot_approve_or_write` | MEASURED |
| Baseline extraction 89.2% exact on 1200 noisy synthetic PDFs; 90% auto-routed at 100% precision; ECE 0.010 | `eval_extraction.py` | MEASURED (synthetic, text PDFs) |
| Retrieval Recall@5 0.988 hybrid+rerank (0.933 BM25) on 240 synthetic questions | `eval_retrieval.py`, hash embedder | MEASURED (not a neural embedder) |
| Entity resolution F1 0.985 suppliers / 0.969 products | `eval_resolution.py` | MEASURED (synthetic) |
| Create PO ~176 rps, validate ~129 rps, p95 164/226 ms | `load_test.py`, in-process, 20 concurrency | MEASURED (relative only) |
| LLM extraction accuracy and cost per PO | `eval_extraction.py --extractor llm` | PENDING (needs key) |
| Neural-embedding retrieval quality | `eval_retrieval.py --embedder openai` | PENDING (needs key) |
| Agent answer quality / tool-selection accuracy | - | PENDING |
| pgvector HNSW path | CI (pgvector image) | PENDING (first CI run) |
| OCR on simulated scans: 75% / 81% / 43% fully-correct POs (clean / mild / poor), total-amount field 95%; every scan routed to human review | `eval_extraction.py --scans` (360 synthetic scans) | MEASURED (simulated scans only) |
| OCR on real scans, phone photos, stamps, handwriting | - | PENDING (needs real documents) |
| Vision-LLM fallback for scans | unit-tested with a scripted model | PENDING (needs key) |

## Next
1. Run the PENDING evals with a real key and record results here.
2. Collect real scanned POs (with permission) to replace the scan simulator; try a layout-aware OCR model.
3. Real ERP adapter behind the existing MCP/outbox interface.
