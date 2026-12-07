-- ProcuraAI core schema. Tenant isolation is enforced in the database with
-- row-level security, so a bug in application code cannot leak across orgs.
-- The app connects as procura_app (non-superuser, no BYPASSRLS) and sets
-- app.current_org per transaction. If it is unset, policies match nothing.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procura_app') THEN
    CREATE ROLE procura_app LOGIN PASSWORD 'procura_app' NOSUPERUSER NOBYPASSRLS;
  END IF;
END $$;

CREATE TABLE organizations (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name       text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email      text NOT NULL UNIQUE,
  name       text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memberships (
  org_id  uuid NOT NULL REFERENCES organizations(id),
  user_id uuid NOT NULL REFERENCES users(id),
  role    text NOT NULL CHECK (role IN ('viewer','buyer','approver','admin')),
  PRIMARY KEY (org_id, user_id)
);

CREATE TABLE suppliers (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id     uuid NOT NULL REFERENCES organizations(id),
  name       text NOT NULL,
  state      text NOT NULL,                       -- GST place of supply
  mov        numeric(14,2) NOT NULL CHECK (mov >= 0),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, name),
  UNIQUE (org_id, id)
);

CREATE TABLE products (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id     uuid NOT NULL REFERENCES organizations(id),
  sku        text NOT NULL,
  name       text NOT NULL,
  hsn        text,
  mrp        numeric(14,2) NOT NULL CHECK (mrp >= 0),
  gst_rate   numeric(5,2)  NOT NULL CHECK (gst_rate BETWEEN 0 AND 100),
  moq        integer NOT NULL DEFAULT 1 CHECK (moq >= 1),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, sku),
  UNIQUE (org_id, id)
);

CREATE TABLE documents (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id      uuid NOT NULL REFERENCES organizations(id),
  kind        text NOT NULL CHECK (kind IN ('contract','purchase_order','invoice','quotation','policy','catalogue','sop')),
  filename    text NOT NULL,
  storage_key text NOT NULL,
  sha256      text NOT NULL,
  version     integer NOT NULL DEFAULT 1,
  status      text NOT NULL DEFAULT 'uploaded'
              CHECK (status IN ('uploaded','processing','indexed','failed')),
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, sha256, version),
  UNIQUE (org_id, id)
);

CREATE TABLE contracts (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id         uuid NOT NULL,
  supplier_id    uuid NOT NULL,
  document_id    uuid,
  effective_from date NOT NULL,
  effective_to   date,
  payment_terms  text,
  created_at     timestamptz NOT NULL DEFAULT now(),
  -- composite FKs: a row can only reference parents in the SAME org
  FOREIGN KEY (org_id, supplier_id) REFERENCES suppliers(org_id, id),
  FOREIGN KEY (org_id, document_id) REFERENCES documents(org_id, id),
  CHECK (effective_to IS NULL OR effective_to >= effective_from),
  UNIQUE (org_id, id)
);

CREATE TABLE contract_prices (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id      uuid NOT NULL,
  contract_id uuid NOT NULL,
  product_id  uuid NOT NULL,
  price       numeric(14,2) NOT NULL CHECK (price >= 0),
  FOREIGN KEY (org_id, contract_id) REFERENCES contracts(org_id, id),
  FOREIGN KEY (org_id, product_id)  REFERENCES products(org_id, id),
  UNIQUE (contract_id, product_id)
);

CREATE TABLE purchase_orders (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id      uuid NOT NULL,
  po_number   text NOT NULL,
  supplier_id uuid NOT NULL,
  buyer_state text NOT NULL,
  tax_type    text NOT NULL CHECK (tax_type IN ('CGST_SGST','IGST')),
  subtotal    numeric(14,2) NOT NULL,
  tax_total   numeric(14,2) NOT NULL,
  total       numeric(14,2) NOT NULL,
  created_by  uuid REFERENCES users(id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, supplier_id) REFERENCES suppliers(org_id, id),
  UNIQUE (org_id, po_number),
  UNIQUE (org_id, id)
);

CREATE TABLE po_items (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id     uuid NOT NULL,
  po_id      uuid NOT NULL,
  line_no    integer NOT NULL CHECK (line_no >= 1),
  product_id uuid NOT NULL,
  qty        integer NOT NULL CHECK (qty > 0),
  unit_price numeric(14,2) NOT NULL CHECK (unit_price >= 0),
  gst_rate   numeric(5,2)  NOT NULL,
  tax_amount numeric(14,2) NOT NULL,
  FOREIGN KEY (org_id, po_id)      REFERENCES purchase_orders(org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, product_id) REFERENCES products(org_id, id),
  UNIQUE (po_id, line_no)
);

CREATE TABLE workflows (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id       uuid NOT NULL REFERENCES organizations(id),
  subject_type text NOT NULL,
  subject_id   uuid NOT NULL,
  state        text NOT NULL DEFAULT 'DRAFT' CHECK (state IN
               ('DRAFT','VALIDATED','PENDING_APPROVAL','APPROVED','EXECUTING',
                'COMPLETED','REJECTED','FAILED','CANCELLED')),
  version      integer NOT NULL DEFAULT 1,          -- optimistic concurrency
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, subject_type, subject_id)
);

CREATE TABLE approvals (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id       uuid NOT NULL,
  workflow_id  uuid NOT NULL,
  requested_by uuid NOT NULL REFERENCES users(id),
  decided_by   uuid REFERENCES users(id),
  decision     text CHECK (decision IN ('approved','rejected')),
  reason       text,
  decided_at   timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, workflow_id) REFERENCES workflows(org_id, id),
  -- four-eyes principle: requester cannot approve their own request
  CHECK (decided_by IS NULL OR decided_by <> requested_by),
  CHECK ((decision IS NULL) = (decided_by IS NULL))
);

-- Append-only logs.
CREATE TABLE workflow_events (
  id          bigserial PRIMARY KEY,
  org_id      uuid NOT NULL,
  workflow_id uuid NOT NULL,
  from_state  text,
  to_state    text NOT NULL,
  actor_id    uuid,
  payload     jsonb NOT NULL DEFAULT '{}',
  created_at  timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, workflow_id) REFERENCES workflows(org_id, id)
);

CREATE TABLE audit_logs (
  id         bigserial PRIMARY KEY,
  org_id     uuid NOT NULL REFERENCES organizations(id),
  actor_id   uuid,
  actor_type text NOT NULL CHECK (actor_type IN ('user','agent','system','mcp_client')),
  action     text NOT NULL,
  resource   text,
  detail     jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Idempotency + transactional outbox for exactly-once-effect external calls.
CREATE TABLE idempotency_keys (
  org_id       uuid NOT NULL REFERENCES organizations(id),
  key          text NOT NULL,
  request_hash text NOT NULL,
  response     jsonb,
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, key)
);

CREATE TABLE outbox (
  id              bigserial PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  topic           text NOT NULL,
  payload         jsonb NOT NULL,
  idempotency_key text NOT NULL,
  status          text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','dead')),
  attempts        integer NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, idempotency_key)
);
CREATE INDEX outbox_pending_idx ON outbox (next_attempt_at) WHERE status = 'pending';

-- ---------------------------------------------------------------------------
-- Defense in depth: workflow transitions are validated in the database too.
-- ---------------------------------------------------------------------------
CREATE FUNCTION check_workflow_transition() RETURNS trigger AS $$
BEGIN
  IF NEW.state = OLD.state THEN RETURN NEW; END IF;
  IF (OLD.state, NEW.state) IN (
      ('DRAFT','VALIDATED'), ('DRAFT','CANCELLED'),
      ('VALIDATED','PENDING_APPROVAL'), ('VALIDATED','CANCELLED'),
      ('PENDING_APPROVAL','APPROVED'), ('PENDING_APPROVAL','REJECTED'),
      ('PENDING_APPROVAL','CANCELLED'),
      ('APPROVED','EXECUTING'), ('APPROVED','CANCELLED'),
      ('EXECUTING','COMPLETED'), ('EXECUTING','FAILED'),
      ('FAILED','EXECUTING')
  ) THEN
    NEW.updated_at := now();
    NEW.version := OLD.version + 1;
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'illegal workflow transition % -> %', OLD.state, NEW.state
    USING ERRCODE = 'check_violation';
END $$ LANGUAGE plpgsql;

CREATE TRIGGER workflows_transition BEFORE UPDATE ON workflows
  FOR EACH ROW EXECUTE FUNCTION check_workflow_transition();

CREATE FUNCTION forbid_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
END $$ LANGUAGE plpgsql;

CREATE TRIGGER workflow_events_append_only BEFORE UPDATE OR DELETE ON workflow_events
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
CREATE TRIGGER audit_logs_append_only BEFORE UPDATE OR DELETE ON audit_logs
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------------------
-- Row-level security: fail closed when app.current_org is unset.
-- ---------------------------------------------------------------------------
CREATE FUNCTION current_org() RETURNS uuid AS $$
  SELECT NULLIF(current_setting('app.current_org', true), '')::uuid
$$ LANGUAGE sql STABLE;

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'memberships','suppliers','products','documents','contracts','contract_prices',
    'purchase_orders','po_items','workflows','approvals','workflow_events',
    'audit_logs','idempotency_keys','outbox']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (org_id = current_org()) WITH CHECK (org_id = current_org())', t);
  END LOOP;
END $$;

ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE organizations FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON organizations USING (id = current_org()) WITH CHECK (id = current_org());

-- Least privilege for the application role.
GRANT USAGE ON SCHEMA public TO procura_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO procura_app;
REVOKE UPDATE, DELETE ON workflow_events, audit_logs FROM procura_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO procura_app;
