"""Entity resolution for messy supplier/product names.

Score = max(char-3gram TF-IDF cosine, token-set overlap) after normalisation that strips
legal suffixes, punctuation and case. Deterministic, no model needed, measurable."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

SUFFIXES = {"pvt", "ltd", "private", "limited", "llp", "inc", "co", "company", "corp", "corporation",
            "the", "and", "of", "enterprises", "enterprise"}
_NON = re.compile(r"[^a-z0-9 ]")


def normalize(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = _NON.sub(" ", s)
    toks = [t for t in s.split() if t not in SUFFIXES]
    return " ".join(toks)


def _grams(s: str, n: int = 3) -> Counter:
    s = f"  {s}  "
    return Counter(s[i:i + n] for i in range(len(s) - n + 1))


@dataclass
class Match:
    key: str
    name: str
    score: float


class Matcher:
    def __init__(self, entities: dict[str, str]):
        """entities: key -> canonical name"""
        self.entities = entities
        self.norm = {k: normalize(v) for k, v in entities.items()}
        self.grams = {k: _grams(v) for k, v in self.norm.items()}
        df: Counter = Counter()
        for g in self.grams.values():
            df.update(g.keys())
        n = max(len(self.grams), 1)
        self.idf = {g: math.log((1 + n) / (1 + c)) + 1 for g, c in df.items()}
        self.vec = {k: self._vec(g) for k, g in self.grams.items()}

    def _vec(self, grams: Counter) -> dict[str, float]:
        v = {g: c * self.idf.get(g, 1.0) for g, c in grams.items()}
        n = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {g: x / n for g, x in v.items()}

    def rank(self, query: str, top: int = 3) -> list[Match]:
        q = normalize(query)
        qv = self._vec(_grams(q))
        qt = set(q.split())
        out = []
        for k, v in self.vec.items():
            cos = sum(x * v.get(g, 0.0) for g, x in qv.items())
            et = set(self.norm[k].split())
            tok = len(qt & et) / len(qt | et) if qt | et else 0.0
            out.append(Match(k, self.entities[k], max(cos, tok)))
        out.sort(key=lambda m: -m.score)
        return out[:top]

    def resolve(self, query: str, threshold: float = 0.6, margin: float = 0.05) -> Match | None:
        """Return the best match only if confident and clearly ahead of the runner-up."""
        r = self.rank(query, 2)
        if not r or r[0].score < threshold:
            return None
        if len(r) > 1 and r[0].score - r[1].score < margin:
            return None
        return r[0]
