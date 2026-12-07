# Customer onboarding playbook (forward-deployed)

| Week | Goal | Exit criterion |
|---|---|---|
| 0 | Collect ~100 historical POs (approved and rejected), supplier + product master, contracts | Data loaded; every supplier and SKU resolvable (use `/v1/resolve/supplier` to find ambiguous names) |
| 1 | Encode the customer's rules: MRP, MOQ, MOV, GST, contract prices (via approved proposals) | Rules engine reproduces the customer's past decisions on the 100 POs; each disagreement explained |
| 2-3 | **Shadow mode**: people decide as usual; the system records what it would do | `/v1/shadow/report` reviewed weekly; every "humans caught, system would pass" case understood and either fixed or documented |
| 4 | Assisted mode: auto-routed extractions skip review for suppliers with a clean record | Auto-route precision measured on the customer's own documents, not ours |
| 5+ | Enable approvals + ERP execution for low-value POs first | Dead-letter queue empty; four-eyes rule respected |

Principles: measure on the customer's documents before claiming anything; keep humans on approval; turn features on per supplier, not globally.
Corrections made in the confirm screen are stored as diffs and become new eval cases.
