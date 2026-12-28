#!/usr/bin/env python3
"""Fit the production claim-payment model on losses 2016-2025, after the locked test.
Refuses to run unless that test passed (outputs/forecast/claim_payment_check.json)."""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "validation")]
from claim_model_check import claims  # noqa: E402
from pipeline import claim_model as cm  # noqa: E402

chk = json.loads((ROOT / "outputs/forecast/claim_payment_check.json").read_text())
assert chk["decision"]["pass"], "the locked test did not pass; not shipping"
d, X = claims(2016, 2025)
m = cm.fit(X, d.paid.to_numpy(), d.limit.to_numpy()); m.save_model(str(cm.MODEL))
s = chk["scenarios"]
cm.META.write_text(json.dumps({"trained_on": "settled NFIP building claims, losses 2016-2025, without Helene", "n_claims": len(d),
                               "features": cm.FEATURES, "locked_test": {k: {"new": v["new"], "shipped": v["shipped"]} for k, v in s.items()}}, indent=1))
print(len(d), {k: round(cm.predict_payment(limit=250000, **v)) for k, v in {
    "3 ft in house, terms unknown": dict(depth_floor_ft=3, floors=1), "3 ft, RC 300k": dict(depth_floor_ft=3, rc=300000, acv=240000, deductible=2000, valuation="RCV"),
    "0.5 ft": dict(depth_floor_ft=.5), "yard only 1 ft": dict(depth_ground_ft=1, depth_floor_ft=-1)}.items()}, np.round(m.num_trees()))
