-- Self-checking DB tests. Run against a fresh database after migrations.
-- Any failed expectation raises and aborts (psql -v ON_ERROR_STOP=1).
\set ON_ERROR_STOP on

INSERT INTO organizations(id,name) VALUES
  ('00000000-0000-0000-0000-00000000000a','OrgA'),
  ('00000000-0000-0000-0000-00000000000b','OrgB');
INSERT INTO users(id,email,name) VALUES
  ('00000000-0000-0000-0000-0000000000a1','a@x','A'),
  ('00000000-0000-0000-0000-0000000000a2','b@x','B');
INSERT INTO suppliers(id,org_id,name,state,mov) VALUES
  ('00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-00000000000a','SupA','KA',1000),
  ('00000000-0000-0000-0000-0000000000c2','00000000-0000-0000-0000-00000000000b','SupB','MH',2000);

SET ROLE procura_app;

DO $$
DECLARE n int; ok boolean;
BEGIN
  -- 1. fail closed with no tenant set
  SELECT count(*) INTO n FROM suppliers;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL fail-closed: saw % rows', n; END IF;

  PERFORM set_config('app.current_org','00000000-0000-0000-0000-00000000000a', false);

  -- 2. only own tenant visible
  SELECT count(*) INTO n FROM suppliers;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL isolation: saw % rows', n; END IF;

  -- 3. cross-tenant insert rejected by RLS
  ok := false;
  BEGIN
    INSERT INTO suppliers(org_id,name,state,mov) VALUES ('00000000-0000-0000-0000-00000000000b','Evil','KA',1);
  EXCEPTION WHEN insufficient_privilege THEN ok := true; END;
  IF NOT ok THEN RAISE EXCEPTION 'FAIL cross-tenant insert allowed'; END IF;

  -- 4. cross-tenant reference rejected by composite FK
  ok := false;
  BEGIN
    INSERT INTO purchase_orders(org_id,po_number,supplier_id,buyer_state,tax_type,subtotal,tax_total,total)
    VALUES ('00000000-0000-0000-0000-00000000000a','PO-X','00000000-0000-0000-0000-0000000000c2','KA','IGST',1,0,1);
  EXCEPTION WHEN foreign_key_violation THEN ok := true; END;
  IF NOT ok THEN RAISE EXCEPTION 'FAIL cross-tenant FK allowed'; END IF;

  -- 5. UPDATE cannot move a row to another tenant
  ok := false;
  BEGIN
    UPDATE suppliers SET org_id='00000000-0000-0000-0000-00000000000b';
  EXCEPTION WHEN insufficient_privilege THEN ok := true; END;
  IF NOT ok THEN RAISE EXCEPTION 'FAIL tenant hop via UPDATE allowed'; END IF;

  -- 6. illegal workflow transition blocked, legal one bumps version
  INSERT INTO workflows(id,org_id,subject_type,subject_id)
    VALUES ('00000000-0000-0000-0000-0000000000f1','00000000-0000-0000-0000-00000000000a','po',gen_random_uuid());
  ok := false;
  BEGIN
    UPDATE workflows SET state='COMPLETED';
  EXCEPTION WHEN check_violation THEN ok := true; END;
  IF NOT ok THEN RAISE EXCEPTION 'FAIL illegal transition allowed'; END IF;
  UPDATE workflows SET state='VALIDATED';
  SELECT version INTO n FROM workflows;
  IF n <> 2 THEN RAISE EXCEPTION 'FAIL version not bumped (%)', n; END IF;

  -- 7. audit log append-only
  INSERT INTO audit_logs(org_id,actor_type,action) VALUES ('00000000-0000-0000-0000-00000000000a','system','x');
  ok := false;
  BEGIN
    UPDATE audit_logs SET action='tamper';
  EXCEPTION WHEN insufficient_privilege THEN ok := true; END;
  IF NOT ok THEN RAISE EXCEPTION 'FAIL audit log mutable'; END IF;
  ok := false;
  BEGIN
    DELETE FROM audit_logs;
  EXCEPTION WHEN insufficient_privilege THEN ok := true; END;
  IF NOT ok THEN RAISE EXCEPTION 'FAIL audit log deletable'; END IF;

  -- 8. four-eyes: requester cannot approve own request
  ok := false;
  BEGIN
    INSERT INTO approvals(org_id,workflow_id,requested_by,decided_by,decision)
    VALUES ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f1',
            '00000000-0000-0000-0000-0000000000a1','00000000-0000-0000-0000-0000000000a1','approved');
  EXCEPTION WHEN check_violation THEN ok := true; END;
  IF NOT ok THEN RAISE EXCEPTION 'FAIL self-approval allowed'; END IF;

  -- 9. idempotent outbox: duplicate key rejected
  INSERT INTO outbox(org_id,topic,payload,idempotency_key)
    VALUES ('00000000-0000-0000-0000-00000000000a','erp.create_po','{}','k1');
  ok := false;
  BEGIN
    INSERT INTO outbox(org_id,topic,payload,idempotency_key)
    VALUES ('00000000-0000-0000-0000-00000000000a','erp.create_po','{}','k1');
  EXCEPTION WHEN unique_violation THEN ok := true; END;
  IF NOT ok THEN RAISE EXCEPTION 'FAIL duplicate outbox key allowed'; END IF;

  RAISE NOTICE 'ALL 9 DB ISOLATION CHECKS PASSED';
END $$;
