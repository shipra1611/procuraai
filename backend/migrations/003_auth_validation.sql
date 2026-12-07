ALTER TABLE users ADD COLUMN password_hash text;

CREATE TABLE validation_runs (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id     uuid NOT NULL,
  po_id      uuid NOT NULL,
  passed     boolean NOT NULL,
  findings   jsonb NOT NULL,
  created_by uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, po_id) REFERENCES purchase_orders(org_id, id) ON DELETE CASCADE
);
CREATE INDEX validation_runs_po_idx ON validation_runs (po_id, created_at DESC);

ALTER TABLE validation_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE validation_runs FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON validation_runs
  USING (org_id = current_org()) WITH CHECK (org_id = current_org());
GRANT SELECT, INSERT ON validation_runs TO procura_app;
-- validation history is evidence: no updates or deletes by the app role
