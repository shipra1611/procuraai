# Deployment runbook (customer pilot)

1. **Infrastructure**: Postgres 16 (+ pgvector if available), one API container, one worker container, the frontend. Apply `backend/migrations/*.sql` in order as a superuser; the app connects as `procura_app`. **Change the `procura_app` password** from the one in `001_init.sql` before any non-demo use.
2. **Secrets**: `JWT_SECRET` (32+ chars, unique per environment), `DATABASE_URL`, optional `OPENAI_API_KEY`. Without a key the LLM features are off, not broken.
3. **OCR**: the API image installs `tesseract-ocr`. Without the binary, scanned PDFs are reported as unreadable and sent to review, never guessed.
3a. **Storage**: documents go to `BLOB_DIR` (mount a persistent volume). S3/MinIO support exists in `blobs.py` but requires `boto3`, which is not in `requirements.txt`.
4. **Worker**: run one or more `python -m app.worker`. Safe to scale out: leases use `SKIP LOCKED`; ERP calls carry idempotency keys. Dead-lettered messages need a human: query `outbox` where status is dead.
5. **Monitoring**: watch outbox backlog and dead-letter count.
6. **Backups**: standard Postgres backups; audit and workflow tables are append-only by grant, so a restore does not lose history.
7. **Rollback**: migrations are forward-only SQL; take a backup before applying.

Not done: TLS termination, rate limiting, secret rotation, token revocation. Add them at the ingress/identity layer before a production pilot.
