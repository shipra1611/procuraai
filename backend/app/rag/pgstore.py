"""Postgres-backed chunk index. Same interface as MemoryIndex (lexical / dense), tenant-scoped by RLS.
Uses pgvector (<=> cosine) when the column is `vector`; otherwise computes cosine in Python
(dev fallback when the extension is unavailable)."""
from __future__ import annotations

import json
import re
from uuid import UUID

import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.ai.llm import Embedder
from app.rag.retrieval import Chunk, terms


class PgIndex:
    def __init__(self, conn: AsyncConnection, org_id: UUID, embedder: Embedder):
        self.conn, self.org_id, self.embedder = conn, org_id, embedder
        self._vec: bool | None = None

    async def _is_vector(self) -> bool:
        if self._vec is None:
            t = (await self.conn.execute(text(
                "SELECT udt_name FROM information_schema.columns "
                "WHERE table_name='document_chunks' AND column_name='embedding'"))).scalar()
            self._vec = t == "vector"
        return self._vec

    async def add_document(self, document_id: UUID, chunks: list[Chunk]) -> None:
        embs = await self.embedder.embed([c.indexed_text for c in chunks])
        vec = await self._is_vector()
        for i, (c, e) in enumerate(zip(chunks, embs)):
            await self.conn.execute(text(
                "INSERT INTO document_chunks(org_id, document_id, chunk_index, section, content, embedding, metadata) "
                f"VALUES (CAST(:o AS uuid), :d, :i, :s, :c, {'CAST(:e AS vector)' if vec else 'CAST(:e AS real[])'}, "
                "CAST(:m AS jsonb))"),
                {"o": str(self.org_id), "d": document_id, "i": i, "s": c.section, "c": c.text,
                 "e": "[" + ",".join(f"{x:.6f}" for x in e) + "]" if vec else [float(x) for x in e],
                 "m": json.dumps(c.meta)})

    @staticmethod
    def _row(r) -> Chunk:
        return Chunk(id=str(r.id), doc_id=str(r.document_id), section=r.section or "", text=r.content,
                     meta=r.metadata if isinstance(r.metadata, dict) else json.loads(r.metadata))

    def _filter(self, doc_ids) -> tuple[str, dict]:
        if doc_ids:
            return "AND document_id = ANY(CAST(:docs AS uuid[]))", {"docs": [str(d) for d in doc_ids]}
        return "", {}

    async def lexical(self, q: str, k: int, doc_ids=None) -> list[Chunk]:
        toks = sorted({re.sub(r"[^a-z0-9]", "", t) for t in terms(q)} - {""})
        if not toks:
            return []
        flt, p = self._filter(doc_ids)
        rows = (await self.conn.execute(text(
            "SELECT id, document_id, section, content, metadata, "
            "ts_rank_cd(tsv, to_tsquery('english', :tq)) AS score FROM document_chunks "
            f"WHERE tsv @@ to_tsquery('english', :tq) AND org_id = CAST(:o AS uuid) {flt} "
            "ORDER BY score DESC LIMIT :k"),
            {"tq": " | ".join(toks), "o": str(self.org_id), "k": k, **p})).all()
        return [self._row(r) for r in rows]

    async def dense(self, q: str, k: int, doc_ids=None) -> list[Chunk]:
        qv = (await self.embedder.embed([q]))[0]
        flt, p = self._filter(doc_ids)
        if await self._is_vector():
            rows = (await self.conn.execute(text(
                "SELECT id, document_id, section, content, metadata FROM document_chunks "
                f"WHERE org_id = CAST(:o AS uuid) {flt} ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"),
                {"o": str(self.org_id), "q": "[" + ",".join(f"{x:.6f}" for x in qv) + "]", "k": k, **p})).all()
            return [self._row(r) for r in rows]
        rows = (await self.conn.execute(text(
            "SELECT id, document_id, section, content, metadata, embedding FROM document_chunks "
            f"WHERE org_id = CAST(:o AS uuid) AND embedding IS NOT NULL {flt}"),
            {"o": str(self.org_id), **p})).all()
        if not rows:
            return []
        M = np.array([r.embedding for r in rows], dtype=np.float32)
        s = M @ np.array(qv, dtype=np.float32)
        return [self._row(rows[i]) for i in np.argsort(-s)[:k]]
