"""Entity-resolution eval: messy supplier/product names -> master records (and refusing non-matches)."""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from app.resolution.matcher import Matcher
from scripts.generate_synthetic import PRD_A, PRD_B, SUP_A, SUP_B, SUP_C

ABBR = {"Industries": "Inds", "Enterprises": "Ents", "Distributors": "Distrib", "Electricals": "Elec",
        "Chemicals": "Chem", "Packaging": "Pkg", "Fasteners": "Fast"}


def variant(rng: random.Random, name: str) -> str:
    toks = name.split()
    kind = rng.choice(["case", "suffix", "typo", "abbr", "drop", "swap", "amp"])
    if kind == "case":
        return name.upper() if rng.random() < .5 else name.lower()
    if kind == "suffix":
        return name + rng.choice([" Pvt Ltd", " Private Limited", " & Co", " (India)", " LLP"])
    if kind == "typo":
        i = rng.randrange(1, len(name) - 2)
        return name[:i] + name[i + 1] + name[i] + name[i + 2:]
    if kind == "abbr":
        return " ".join(ABBR.get(t, t) for t in toks)
    if kind == "drop" and len(toks) > 2:
        return " ".join(toks[:-1])
    if kind == "swap" and len(toks) > 2:
        return " ".join([toks[1], toks[0]] + toks[2:])
    return name.replace(" ", "  ") + "."


def run(entities: dict[str, str], negatives: list[str], rng, per=6):
    m = Matcher(entities)
    tp = fp = fn = 0
    neg_fp = 0
    for k, nm in entities.items():
        for _ in range(per):
            r = m.resolve(variant(rng, nm))
            if r is None:
                fn += 1
            elif r.key == k:
                tp += 1
            else:
                fp += 1
    for n in negatives:
        if m.resolve(n) is not None:
            neg_fp += 1
    fp_all = fp + neg_fp
    P = tp / (tp + fp_all) if tp + fp_all else 1.0
    R = tp / (tp + fn + fp) if tp + fn + fp else 1.0
    return dict(entities=len(entities), positives=len(entities) * per, negatives=len(negatives),
                precision=round(P, 4), recall=round(R, 4), f1=round(2 * P * R / (P + R), 4),
                wrong_match=fp, missed=fn, negative_false_matches=neg_fp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=2)
    ap.add_argument("--out", default="../docs/eval/resolution.json")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    sup, seen = {}, set()
    while len(sup) < 60:
        n = f"{rng.choice(SUP_A)} {rng.choice(SUP_B)} {rng.choice(SUP_C)}"
        if n not in seen:
            seen.add(n); sup[f"S{len(sup)}"] = n
    prod, pseen = {}, set()
    while len(prod) < 60:
        n = f"{rng.choice(PRD_A)} {rng.choice(PRD_B)} {rng.choice([6, 8, 10, 12, 16, 20, 25])}mm"
        if n not in pseen:
            pseen.add(n); prod[f"P{len(prod)}"] = n
    neg_sup = ["Quantum Biotech Labs", "Himalaya Tea Estates", "Zeta Software Services", "Greenfield Organics", "Blue Ocean Logistics"] * 6
    neg_prod = ["Laptop Stand 14 inch", "Office Chair Ergonomic", "Printer Toner Black", "Whiteboard Marker Set", "USB Hub 4 Port"] * 6
    out = dict(suppliers=run(sup, neg_sup, rng), products=run(prod, neg_prod, rng))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
