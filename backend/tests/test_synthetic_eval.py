from scripts.eval_rules import evaluate
from scripts.generate_synthetic import generate, to_json
import json


def _roundtrip(obj):
    return json.loads(json.dumps(obj, default=to_json))


def test_engine_matches_gold_on_synthetic_set():
    """Regression guard: engine and generator agree on 400 POs across all 8 defect types.
    (This validates the rules, not AI accuracy; extraction evals come later.)"""
    master, rows = generate(400, seed=11)
    res = evaluate(_roundtrip(master), _roundtrip(rows))
    assert res["po_exact_match"] == 1.0, res
    assert len(res["per_code"]) >= 8
