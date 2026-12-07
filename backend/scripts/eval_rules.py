"""Evaluate the deterministic rules engine against synthetic gold labels."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from app.domain.rules.engine import validate_po
from app.domain.rules.models import MasterData, PurchaseOrder


def evaluate(master: dict, rows: list[dict]) -> dict:
    md = MasterData.model_validate(master)
    tp, fp, fn = defaultdict(int), defaultdict(int), defaultdict(int)
    exact = 0
    for r in rows:
        res = validate_po(PurchaseOrder.model_validate(r["po"]), md)
        pred = {f.code for f in res.findings if f.severity.value == "error"}
        gold = set(r["gold"])
        exact += pred == gold
        for c in pred | gold:
            if c in pred and c in gold: tp[c] += 1
            elif c in pred: fp[c] += 1
            else: fn[c] += 1
    per_code = {}
    for c in sorted(set(tp) | set(fp) | set(fn)):
        p = tp[c] / (tp[c] + fp[c]) if tp[c] + fp[c] else 1.0
        rc = tp[c] / (tp[c] + fn[c]) if tp[c] + fn[c] else 1.0
        per_code[c] = dict(precision=round(p, 4), recall=round(rc, 4), support=tp[c] + fn[c])
    return dict(n=len(rows), po_exact_match=round(exact / len(rows), 4), per_code=per_code)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    d = Path(a.data)
    master = json.loads((d.parent / "synthetic_master.json").read_text())
    rows = [json.loads(l) for l in d.read_text().splitlines()]
    res = evaluate(master, rows)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
