"""Retrieval ablation on a synthetic contract corpus (40 near-identical contracts, ~240 questions).

Default embedder is the offline HashEmbedder (lexical hashing), so the 'dense' rows are NOT a
semantic-embedding result. Run with --embedder openai (needs OPENAI_API_KEY) for real dense numbers."""
from __future__ import annotations

import argparse
import asyncio
import json
import random
from decimal import Decimal
from pathlib import Path

from app.ai.llm import HashEmbedder, OpenAIEmbedder
from app.rag.contracts_gen import make_contract, make_questions
from app.rag.retrieval import MemoryIndex, chunk_document, metrics, retrieve
from app.resolution.matcher import Matcher
from scripts.generate_synthetic import PRD_A, PRD_B, SUP_A, SUP_B, SUP_C, build_master


def build_corpus(seed: int, n_contracts: int = 40):
    rng = random.Random(seed)
    master = build_master(rng)
    prods = list(master["products"].values())
    names: set[str] = set()
    contracts = []
    while len(contracts) < n_contracts:
        nm = f"{rng.choice(SUP_A)} {rng.choice(SUP_B)} {rng.choice(SUP_C)}"
        if nm in names:
            continue
        names.add(nm)
        picks = rng.sample(prods, 14)
        prices = [(p["sku"], p["name"], (p["mrp"] * Decimal(str(round(rng.uniform(.7, .95), 3)))).quantize(Decimal("0.01")))
                  for p in picks]
        sup = dict(id=f"S{len(contracts):03d}", name=nm)
        contracts.append(make_contract(rng, "Acme Manufacturing Pvt Ltd", sup, prices, len(contracts)))
    return rng, contracts


async def run(seed: int, embedder_name: str):
    rng, contracts = build_corpus(seed)
    emb = OpenAIEmbedder() if embedder_name == "openai" else HashEmbedder()
    idx = MemoryIndex(emb)
    chunks = []
    for c in contracts:
        chunks += chunk_document(c["supplier_id"], c["text"],
                                 dict(doc_title=f"Contract with {c['supplier_name']}", supplier_id=c["supplier_id"]))
    await idx.add(chunks)
    qs = make_questions(rng, contracts, per_contract=6)
    matcher = Matcher({c["supplier_id"]: c["supplier_name"] for c in contracts})
    gold = []
    for q in qs:
        g = {ch.id for ch in chunks if ch.doc_id == q["supplier_id"] and ch.section == q["section"]
             and (not q["sku"] or q["sku"] in ch.text)}
        gold.append(g)
    results = {}
    for mode in ["bm25", "dense", "hybrid", "hybrid+rerank", "hybrid+rerank+supplier_filter"]:
        ranked = []
        for q in qs:
            doc_ids = None
            m = mode
            if mode.endswith("supplier_filter"):
                # query understanding: find the supplier mentioned inside the question
                top = matcher.rank(q["q"], 1)[0]
                doc_ids = {top.key} if top.score >= 0.25 else None
                m = "hybrid+rerank"
            r = await retrieve(idx, q["q"], 5, m, doc_ids)
            ranked.append([c.id for c in r])
        results[mode] = metrics(ranked, gold)
    supplier_filter_acc = sum(
        (matcher.rank(q["q"], 1)[0].key == q["supplier_id"]) for q in qs) / len(qs)
    return dict(embedder=emb.name, n_chunks=len(chunks), n_questions=len(qs), n_contracts=len(contracts),
                supplier_detection_accuracy=round(supplier_filter_acc, 4), results=results)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=4)
    ap.add_argument("--embedder", choices=["hash", "openai"], default="hash")
    ap.add_argument("--out", default="../docs/eval/retrieval_hash.json")
    a = ap.parse_args()
    out = asyncio.run(run(a.seed, a.embedder))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
