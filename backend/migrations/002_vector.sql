-- RAG storage. Uses pgvector (vector(1536) + HNSW) when the extension is available,
-- otherwise falls back to real[] so the schema and the lexical path still work
-- (dense search then runs in Python over the tenant's chunks; dev/test only).
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector') THEN
    CREATE EXTENSION IF NOT EXISTS vector;
    CREATE TABLE document_chunks (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      org_id uuid NOT NULL, document_id uuid NOT NULL, chunk_index integer NOT NULL,
      section text, page integer, content text NOT NULL,
      embedding vector(1536),
      tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
      metadata jsonb NOT NULL DEFAULT '{}',
      FOREIGN KEY (org_id, document_id) REFERENCES documents(org_id, id) ON DELETE CASCADE,
      UNIQUE (document_id, chunk_index));
    CREATE INDEX document_chunks_emb_idx ON document_chunks USING hnsw (embedding vector_cosine_ops);
  ELSE
    CREATE TABLE document_chunks (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      org_id uuid NOT NULL, document_id uuid NOT NULL, chunk_index integer NOT NULL,
      section text, page integer, content text NOT NULL,
      embedding real[],
      tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
      metadata jsonb NOT NULL DEFAULT '{}',
      FOREIGN KEY (org_id, document_id) REFERENCES documents(org_id, id) ON DELETE CASCADE,
      UNIQUE (document_id, chunk_index));
  END IF;
END $$;
CREATE INDEX document_chunks_tsv_idx ON document_chunks USING gin (tsv);
ALTER TABLE document_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_chunks FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON document_chunks
  USING (org_id = current_org()) WITH CHECK (org_id = current_org());
GRANT SELECT, INSERT, UPDATE, DELETE ON document_chunks TO procura_app;
