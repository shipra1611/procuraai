"""Extraction eval on synthetic noisy PDFs: accuracy, calibration (ECE), routing, per-template.

  python -m scripts.eval_extraction --n 900 --train      # trains + saves calibrator, writes report
  python -m scripts.eval_extraction --extractor llm      # needs OPENAI_API_KEY (your own run)
  python -m scripts.eval_extraction --scans --train      # OCR path on simulated scans (needs tesseract)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import numpy as np

from app.extraction.baseline import parse_lines, parse_pdf
from app.extraction.calibration import Calibrator, ece, features
from app.extraction.pipeline import check_skus
from app.extraction.pdfgen import TEMPLATES, render_po_pdf, scan_pdf
from app.resolution.matcher import Matcher
from scripts.generate_synthetic import generate


def D(x):
    return None if x is None else Decimal(str(x))


def compare(po, gold: dict, supplier_ok: bool) -> dict[str, bool]:
    g = gold
    r = {
        "po_number": po.po_number == g["po_number"],
        "supplier": supplier_ok,
        "buyer_state": po.buyer_state == g["buyer_state"],
        "tax_type": po.tax_type == g["tax_type"],
        "subtotal": po.subtotal is not None and po.subtotal == D(g["stated_subtotal"]),
        "tax": po.tax is not None and po.tax == D(g["stated_tax"]),
        "total": po.total is not None and po.total == D(g["stated_total"]),
    }
    gl = [(l["sku"], int(l["qty"]), D(l["unit_price"]), D(l["gst_rate"]), D(l["tax_amount"])) for l in g["lines"]]
    pl = [(l.sku, l.qty, l.unit_price, l.gst_rate, l.tax_amount) for l in po.lines]
    r["lines"] = gl == pl
    return r


async def run(n: int, seed: int, extractor: str, scans: bool = False):
    master, rows = generate(n, seed=seed, defect_rate=0.5)
    matcher = Matcher({k: v["name"] for k, v in master["suppliers"].items()})
    rng = random.Random(seed + 1)
    recs = []
    llm_ex = None
    if extractor == "llm":
        from app.ai.llm import get_llm
        from app.extraction.llm_extractor import LLMExtractor
        llm = get_llm()
        if llm is None:
            raise SystemExit("set OPENAI_API_KEY to evaluate the LLM extractor")
        llm_ex = LLMExtractor(llm)
    pdfs, meta = [], []
    for i, r in enumerate(rows):
        tpl = TEMPLATES[i % 3]
        noise = rng.choice([0, 1, 2, 2])
        pdf = render_po_pdf(r["po"], master, tpl, rng, noise)
        level = None
        if scans:
            level = rng.choice([0, 1, 1, 2, 2])
            pdf = scan_pdf(pdf, rng, level)
        pdfs.append(pdf)
        meta.append((tpl, noise, level))
    ocr_out = None
    if scans:
        from app.extraction.ocr import ocr_many, tesseract_available
        if not tesseract_available():
            raise SystemExit("tesseract is required for --scans")
        import os
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")
        ocr_out = ocr_many(pdfs, workers=os.cpu_count() or 2)
    for i, r in enumerate(rows):
        tpl, noise, level = meta[i]
        pdf = pdfs[i]
        if scans:
            po = parse_lines(ocr_out[i][0])
            check_skus(po, set(master["products"]))   # same master-aware repair the pipeline applies
        else:
            po = await llm_ex.extract(pdf) if llm_ex else parse_pdf(pdf)
        m = matcher.resolve(po.supplier_name) if po.supplier_name else None
        sup_ok = m is not None and m.key == r["po"]["supplier_id"]
        cmp = compare(po, r["po"], sup_ok)
        sc = mg = 0.0
        if po.supplier_name:
            rk = matcher.rank(po.supplier_name, 2)
            sc, mg = rk[0].score, rk[0].score - (rk[1].score if len(rk) > 1 else 0.0)
        recs.append(dict(tpl=tpl, noise=noise, scan_level=level, x=features(po, sc, mg), cmp=cmp, ok=all(cmp.values()),
                         empty=not po.lines and po.po_number is None))
    return recs


def report(recs, train: bool, cal_path: Path | None, scans: bool = False):
    X = np.array([r["x"] for r in recs])
    y = np.array([float(r["ok"]) for r in recs])
    n = len(recs)
    a, b = int(n * 0.5), int(n * 0.75)  # train / validation / test
    cal = Calibrator().fit(X[:a], y[:a])
    pv = np.array([cal.proba(list(x)) for x in X[a:b]])
    cal.choose_thresholds(pv, y[a:b])
    pt = np.array([cal.proba(list(x)) for x in X[b:]])
    yt = y[b:]
    auto = pt >= cal.t_hi
    e, bins = ece(pt, yt)
    by = defaultdict(list)
    for r in recs[b:]:
        by[r["tpl"]].append(r["ok"])
    fields = defaultdict(list)
    for r in recs:
        for k, v in r["cmp"].items():
            fields[k].append(v)
    out = dict(
        n=n, po_exact_match_all=round(float(y.mean()), 4),
        field_accuracy={k: round(float(np.mean(v)), 4) for k, v in fields.items()},
        exact_match_by_template_test={k: round(float(np.mean(v)), 4) for k, v in by.items()},
        exact_match_by_scan_level=({str(lv): round(float(np.mean([r["ok"] for r in recs if r["scan_level"] == lv])), 4)
                                    for lv in sorted({r["scan_level"] for r in recs})} if scans else None),
        exact_match_by_noise={str(nz): round(float(np.mean([r["ok"] for r in recs if r["noise"] == nz])), 4)
                              for nz in sorted({r["noise"] for r in recs})},
        calibration=dict(split="test", n=int(len(yt)), ece=round(e, 4), reliability=bins),
        routing_test=dict(t_hi=round(cal.t_hi, 4), t_lo=cal.t_lo,
                          auto_rate=round(float(auto.mean()), 4),
                          auto_precision=round(float(yt[auto].mean()), 4) if auto.any() else None,
                          review_rate=round(float((~auto & ~np.array([r["empty"] for r in recs[b:]])).mean()), 4),
                          reject_rate=round(float(np.array([r["empty"] for r in recs[b:]]).mean()), 4),
                          failures_caught_pct=round(float((~auto & (yt == 0)).sum() / max((yt == 0).sum(), 1)) * 100, 1),
                          llm_calls_saved_pct=round(float(auto.mean()) * 100, 1)),
    )
    if train and cal_path:
        Cal = cal
        Cal.save(cal_path)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=900)
    ap.add_argument("--seed", type=int, default=21)
    ap.add_argument("--extractor", choices=["baseline", "llm"], default="baseline")
    ap.add_argument("--train", action="store_true", help="save the calibrator (calibrator_scan.json with --scans)")
    ap.add_argument("--scans", action="store_true", help="simulate scanning each PDF and extract through OCR")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    a.out = a.out or ("../docs/eval/extraction_scans.json" if a.scans else "../docs/eval/extraction_baseline.json")
    recs = asyncio.run(run(a.n, a.seed, a.extractor, a.scans))
    from app.extraction.calibration import CAL_PATH, SCAN_CAL_PATH
    out = report(recs, a.train, SCAN_CAL_PATH if a.scans else CAL_PATH, a.scans)
    out["extractor"] = "baseline+ocr" if a.scans else a.extractor
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
