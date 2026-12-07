-- Outbox claiming across tenants without giving the app role BYPASSRLS:
-- a SECURITY DEFINER function (owned by the migration role) claims rows with a visibility lease.
CREATE FUNCTION claim_outbox(batch int, lease_seconds int)
RETURNS TABLE (id bigint, org_id uuid, topic text, payload jsonb, idempotency_key text, attempts int)
LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
  UPDATE outbox o SET attempts = o.attempts + 1,
                      next_attempt_at = now() + make_interval(secs => lease_seconds)
  WHERE o.id IN (SELECT x.id FROM outbox x
                 WHERE x.status = 'pending' AND x.next_attempt_at <= now()
                 ORDER BY x.id LIMIT batch FOR UPDATE SKIP LOCKED)
  RETURNING o.id, o.org_id, o.topic, o.payload, o.idempotency_key, o.attempts;
$$;
REVOKE ALL ON FUNCTION claim_outbox(int, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_outbox(int, int) TO procura_app;

CREATE TABLE agent_runs (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id     uuid NOT NULL REFERENCES organizations(id),
  user_id    uuid REFERENCES users(id),
  question   text NOT NULL,
  answer     text,
  status     text NOT NULL DEFAULT 'running' CHECK (status IN ('running','completed','budget_exceeded','failed')),
  steps      integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE TABLE agent_tool_calls (
  id          bigserial PRIMARY KEY,
  org_id      uuid NOT NULL,
  run_id      uuid NOT NULL,
  tool        text NOT NULL,
  arguments   jsonb NOT NULL,
  result      text,
  error       text,
  duration_ms integer,
  created_at  timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, run_id) REFERENCES agent_runs(org_id, id)
);
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['agent_runs','agent_tool_calls']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (org_id = current_org()) WITH CHECK (org_id = current_org())', t);
  END LOOP;
END $$;
GRANT SELECT, INSERT, UPDATE ON agent_runs TO procura_app;
GRANT SELECT, INSERT ON agent_tool_calls TO procura_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO procura_app;
