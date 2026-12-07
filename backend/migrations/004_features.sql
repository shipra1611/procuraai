-- Extraction results, contract rule proposals (human-approved), shadow mode, ERP simulator state.
CREATE TABLE extractions (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id           uuid NOT NULL,
  document_id      uuid NOT NULL,
  extractor        text NOT NULL,
  extracted        jsonb NOT NULL,
  field_confidence jsonb NOT NULL DEFAULT '{}',
  confidence       numeric(5,4) NOT NULL,
  route            text NOT NULL CHECK (route IN ('auto','review','reject')),
  supplier_id      uuid,
  corrections      jsonb,                 -- reviewer edits: feeds the eval set
  po_id            uuid,
  created_by       uuid REFERENCES users(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, document_id) REFERENCES documents(org_id, id)
);

CREATE TABLE contract_rule_proposals (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id        uuid NOT NULL,
  supplier_id   uuid NOT NULL,
  document_id   uuid,
  prices        jsonb NOT NULL,          -- [{sku, price, evidence}]
  payment_terms text,
  status        text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
  proposed_by   uuid REFERENCES users(id),
  decided_by    uuid REFERENCES users(id),
  decided_at    timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, supplier_id) REFERENCES suppliers(org_id, id),
  FOREIGN KEY (org_id, document_id) REFERENCES documents(org_id, id),
  CHECK (decided_by IS NULL OR decided_by <> proposed_by)
);

CREATE TABLE shadow_decisions (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id                uuid NOT NULL,
  po_id                 uuid NOT NULL,
  human_decision        text NOT NULL CHECK (human_decision IN ('approve','reject')),
  system_recommendation text NOT NULL CHECK (system_recommendation IN ('approve','reject')),
  note                  text,
  recorded_by           uuid REFERENCES users(id),
  created_at            timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, po_id) REFERENCES purchase_orders(org_id, id) ON DELETE CASCADE,
  UNIQUE (po_id)
);

-- Simulated ERP: effects are keyed by idempotency key so duplicates are observable.
CREATE TABLE erp_sim_orders (
  org_id          uuid NOT NULL,
  idempotency_key text NOT NULL,
  po_number       text NOT NULL,
  payload         jsonb NOT NULL,
  received_count  integer NOT NULL DEFAULT 1,
  created_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, idempotency_key)
);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['extractions','contract_rule_proposals','shadow_decisions','erp_sim_orders']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (org_id = current_org()) WITH CHECK (org_id = current_org())', t);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE ON %I TO procura_app', t);
  END LOOP;
END $$;
