"""Structure-aware chunking, BM25, hybrid fusion (RRF), reranking, citation verification."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from app.ai.llm import Embedder, tokenize

STOP = set("a an and are as at be by for from how in is it of on or that the to what which with does do many "
           "long shall within each".split())
HEADING = re.compile(r"^(\d+\.\s+[A-Z][A-Z &/-]+|SUPPLY AGREEMENT)$")


@dataclass
class Chunk:
    id: str
    doc_id: str
    section: str
    text: str
    meta: dict = field(default_factory=dict)

    @property
    def indexed_text(self) -> str:
        """Contextual header: chunks carry document + section so 'payment terms' in 40 near-identical
        contracts can still be told apart by supplier."""
        return f"{self.meta.get('doc_title', '')} | {self.section} | {self.text}"


def chunk_document(doc_id: str, text: str, meta: dict, max_rows: int = 6) -> list[Chunk]:
    """Split on numbered headings; split long list-like sections into groups of rows."""
    sections: list[tuple[str, list[str]]] = []
    cur: tuple[str, list[str]] | None = None
    for ln in (l.rstrip() for l in text.splitlines()):
        if not ln.strip():
            continue
        if HEADING.match(ln.strip()):
            cur = (ln.strip(), [])
            sections.append(cur)
        elif cur is not None:
            cur[1].append(ln.strip())
    out: list[Chunk] = []
    for title, lines in sections:
        if len(lines) > max_rows + 1:
            intro, rows = lines[0], lines[1:]
            groups = [rows[i:i + max_rows] for i in range(0, len(rows), max_rows)]
            parts = [[intro] + g for g in groups]
        else:
            parts = [lines]
        for j, p in enumerate(parts):
            out.append(Chunk(id=f"{doc_id}:{len(out)}", doc_id=doc_id, section=title,
                             text="\n".join(p), meta=dict(meta, part=j)))
    return out


def terms(text: str) -> list[str]:
    return [t for t in tokenize(text) if t not in STOP]


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.docs, self.k1, self.b = docs, k1, b
        self.tf = [Counter(d) for d in docs]
        self.len = np.array([len(d) for d in docs], dtype=float)
        self.avg = self.len.mean() if len(docs) else 1.0
        df: Counter = Counter()
        for c in self.tf:
            df.update(c.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def scores(self, q: list[str]) -> np.ndarray:
        s = np.zeros(len(self.docs))
        for t in set(q):
            if t not in self.idf:
                continue
            for i, tf in enumerate(self.tf):
                f = tf.get(t, 0)
                if f:
                    s[i] += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.len[i] / self.avg))
        return s


def rrf(rankings: list[list[str]], k: int = 60) -> list[tuple[str, float]]:
    sc: dict[str, float] = {}
    for r in rankings:
        for pos, cid in enumerate(r):
            sc[cid] = sc.get(cid, 0.0) + 1.0 / (k + pos + 1)
    return sorted(sc.items(), key=lambda x: -x[1])


class LexicalReranker:
    """Offline reranker: query-term coverage + bigram overlap + rare-term weighting.
    Swap for a cross-encoder in production (same interface)."""
    name = "lexical-rerank"

    def __init__(self, idf: dict[str, float] | None = None):
        self.idf = idf or {}

    def score(self, query: str, chunk: Chunk) -> float:
        q = terms(query)
        c = terms(chunk.indexed_text)
        cs, qs = set(c), set(q)
        if not qs:
            return 0.0
        w = lambda t: self.idf.get(t, 1.0)
        cover = sum(w(t) for t in qs if t in cs) / sum(w(t) for t in qs)
        qb = set(zip(q, q[1:]))
        cb = set(zip(c, c[1:]))
        bi = len(qb & cb) / len(qb) if qb else 0.0
        return 0.7 * cover + 0.3 * bi

    def rerank(self, query: str, chunks: list[Chunk]) -> list[Chunk]:
        return sorted(chunks, key=lambda ch: -self.score(query, ch))


class MemoryIndex:
    """In-memory per-tenant index with the same retrieval interface as the Postgres store.
    Used for offline evals and unit tests."""

    def __init__(self, embedder: Embedder):
        self.embedder = embedder
        self.chunks: list[Chunk] = []
        self.vecs: np.ndarray | None = None
        self.bm25: BM25 | None = None

    async def add(self, chunks: list[Chunk]):
        self.chunks += chunks
        embs = await self.embedder.embed([c.indexed_text for c in chunks])
        arr = np.array(embs, dtype=np.float32)
        self.vecs = arr if self.vecs is None else np.vstack([self.vecs, arr])
        self.bm25 = BM25([terms(c.indexed_text) for c in self.chunks])
        self.idf = self.bm25.idf

    def _mask(self, doc_ids):
        return np.array([c.doc_id in doc_ids for c in self.chunks]) if doc_ids else np.ones(len(self.chunks), bool)

    async def lexical(self, q: str, k: int, doc_ids=None) -> list[Chunk]:
        s = self.bm25.scores(terms(q))
        s = np.where(self._mask(doc_ids), s, -1)
        return [self.chunks[i] for i in np.argsort(-s)[:k] if s[i] > 0]

    async def dense(self, q: str, k: int, doc_ids=None) -> list[Chunk]:
        qv = np.array((await self.embedder.embed([q]))[0], dtype=np.float32)
        s = np.where(self._mask(doc_ids), self.vecs @ qv, -9)
        return [self.chunks[i] for i in np.argsort(-s)[:k] if s[i] > -9]


async def retrieve(index, query: str, k: int = 5, mode: str = "hybrid+rerank", doc_ids=None,
                   reranker: LexicalReranker | None = None, pool: int = 20) -> list[Chunk]:
    """mode: bm25 | dense | hybrid | hybrid+rerank"""
    if mode == "bm25":
        return (await index.lexical(query, k, doc_ids))
    if mode == "dense":
        return (await index.dense(query, k, doc_ids))
    lex, den = await index.lexical(query, pool, doc_ids), await index.dense(query, pool, doc_ids)
    by_id = {c.id: c for c in lex + den}
    fused = [by_id[i] for i, _ in rrf([[c.id for c in lex], [c.id for c in den]])]
    if mode == "hybrid":
        return fused[:k]
    rr = reranker or LexicalReranker(getattr(index, "idf", None))
    return rr.rerank(query, fused[:pool])[:k]


_NUM = re.compile(r"\d+(?:\.\d+)?")


def verify_citations(answer: str, cited: list[Chunk]) -> dict:
    """Deterministic citation check: every number in the answer must appear in a cited chunk."""
    if not cited:
        return dict(ok=False, reason="no citations", unsupported=[])
    support = set(_NUM.findall(" ".join(c.text for c in cited)))
    unsupported = [n for n in _NUM.findall(answer) if n not in support]
    return dict(ok=not unsupported, reason="unsupported numbers" if unsupported else "ok", unsupported=unsupported)


# ---- metrics
def metrics(ranked_ids: list[list[str]], gold: list[set[str]], ks=(1, 3, 5)) -> dict:
    out = {f"recall@{k}": float(np.mean([bool(set(r[:k]) & g) for r, g in zip(ranked_ids, gold)])) for k in ks}
    rr, nd = [], []
    for r, g in zip(ranked_ids, gold):
        rank = next((i + 1 for i, x in enumerate(r) if x in g), None)
        rr.append(1 / rank if rank else 0.0)
        dcg = sum(1 / math.log2(i + 2) for i, x in enumerate(r[:5]) if x in g)
        idcg = sum(1 / math.log2(i + 2) for i in range(min(len(g), 5)))
        nd.append(dcg / idcg if idcg else 0.0)
    out["mrr"], out["ndcg@5"] = float(np.mean(rr)), float(np.mean(nd))
    return {k: round(v, 4) for k, v in out.items()}
