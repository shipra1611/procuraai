"""Confidence for extraction results: logistic regression over document self-consistency
features, with measured calibration (ECE) and routing thresholds chosen on a validation split."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import numpy as np

from app.extraction.models import ExtractedPO

TOL = Decimal("0.02")
HEADER = ["po_number", "supplier_name", "buyer_state", "tax_type", "subtotal", "tax", "total"]
FEATURES = (["template_known"] + [f"has_{h}" for h in HEADER] +
            ["has_lines", "line_arith_ok", "sum_sub_ok", "total_ok", "sum_tax_ok", "unparsed",
             "fallback", "min_field_conf", "supplier_score", "supplier_margin"])
CAL_PATH = Path(__file__).with_name("calibrator.json")
SCAN_CAL_PATH = Path(__file__).with_name("calibrator_scan.json")   # trained on simulated scans (OCR path)


def _close(a, b) -> bool:
    return a is not None and b is not None and abs(Decimal(a) - Decimal(b)) <= TOL


def features(po: ExtractedPO, supplier_score: float = 0.0, supplier_margin: float = 0.0) -> list[float]:
    hdr = [float(getattr(po, h) is not None) for h in HEADER]
    ls = [l for l in po.lines if None not in (l.qty, l.unit_price, l.gst_rate, l.tax_amount)]
    arith = [_close((Decimal(l.qty) * l.unit_price * l.gst_rate / 100).quantize(Decimal("0.01")), l.tax_amount)
             for l in ls]
    sub = sum((Decimal(l.qty) * l.unit_price for l in ls), Decimal(0)) if ls else None
    tax = sum((l.tax_amount for l in ls), Decimal(0)) if ls else None
    fc = list(po.field_confidence.values())
    return [
        float(po.template != "unknown"),
        *hdr,
        float(len(po.lines) > 0),
        sum(arith) / len(arith) if arith else 0.0,
        float(_close(sub, po.subtotal)),
        float(po.subtotal is not None and po.tax is not None and _close(po.subtotal + po.tax, po.total)),
        float(_close(tax, po.tax)),
        float(any("not parsed" in w for w in po.warnings)),
        float(any("fallback" in w for w in po.warnings)),
        min(fc) if fc else 0.0,
        supplier_score,
        supplier_margin,
    ]


@dataclass
class Calibrator:
    w: list[float] = field(default_factory=lambda: [0.0] * len(FEATURES))
    b: float = 0.0
    mu: list[float] = field(default_factory=lambda: [0.0] * len(FEATURES))
    sd: list[float] = field(default_factory=lambda: [1.0] * len(FEATURES))
    t_hi: float = 0.9
    t_lo: float = 0.1

    def proba(self, x: list[float]) -> float:
        z = float(np.dot((np.array(x) - self.mu) / self.sd, self.w) + self.b)
        return 1 / (1 + math.exp(-max(min(z, 30), -30)))

    def fit(self, X: np.ndarray, y: np.ndarray, l2: float = 1.0, iters: int = 400, lr: float = 0.3):
        self.mu = X.mean(0).tolist()
        sd = X.std(0)
        self.sd = np.where(sd < 1e-9, 1.0, sd).tolist()
        Z = (X - self.mu) / self.sd
        w, b = np.zeros(Z.shape[1]), 0.0
        for _ in range(iters):
            p = 1 / (1 + np.exp(-(Z @ w + b)))
            gw = Z.T @ (p - y) / len(y) + l2 * w / len(y)
            gb = float(np.mean(p - y))
            w -= lr * gw
            b -= lr * gb
        self.w, self.b = w.tolist(), b
        return self

    def choose_thresholds(self, probs: np.ndarray, correct: np.ndarray, target_precision=0.99, min_n=30):
        best = None
        for t in sorted(set(np.round(probs, 4)), reverse=True):
            sel = probs >= t
            if sel.sum() < min_n:
                continue
            if correct[sel].mean() >= target_precision:
                best = float(t)  # keep lowering the threshold while precision holds
        # never auto-approve below 0.5: below that a document is more likely wrong than right
        self.t_hi = max(best, 0.5) if best is not None else 1.01
        self.t_lo = 0.10

    def route(self, p: float, po: ExtractedPO | None = None) -> str:
        """auto: confident. reject: nothing usable was read. review: everything else (a human can fix it)."""
        if p >= self.t_hi:
            return "auto"
        if po is not None and not po.lines and po.po_number is None:
            return "reject"
        return "review"

    def save(self, path: Path = CAL_PATH):
        path.write_text(json.dumps(self.__dict__, indent=1))

    @classmethod
    def load(cls, path: Path = CAL_PATH) -> "Calibrator":
        if not path.exists():
            return cls(t_hi=1.01)  # untrained: everything goes to human review
        return cls(**json.loads(path.read_text()))


def ece(probs: np.ndarray, correct: np.ndarray, bins: int = 10) -> tuple[float, list[dict]]:
    edges = np.linspace(0, 1, bins + 1)
    total, rows = 0.0, []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (probs >= lo) & ((probs < hi) if hi < 1 else (probs <= hi))
        if m.sum():
            gap = abs(correct[m].mean() - probs[m].mean())
            total += gap * m.sum() / len(probs)
            rows.append(dict(bin=f"{lo:.1f}-{hi:.1f}", n=int(m.sum()), mean_conf=round(float(probs[m].mean()), 3),
                             accuracy=round(float(correct[m].mean()), 3)))
    return float(total), rows
