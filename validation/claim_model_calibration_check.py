#!/usr/bin/env python3
"""EXPLORATORY (not pre-registered): does scaling by settled claims still fix a storm's
total with the trained payment model? Model trained to 2023; events from 2024-2025."""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "validation")]
from backend.loss_calibration import storm_factor  # noqa: E402
from claim_model_check import TERMS_UNKNOWN, claims  # noqa: E402
from pipeline import claim_model as cm  # noqa: E402

td, tX = claims(2016, 2023); d, X = claims(2024, 2025)
m = cm.fit(tX, td.paid.to_numpy(), td.limit.to_numpy())
X[TERMS_UNKNOWN] = np.nan
p, a = np.clip(m.predict(X), 0, 1) * d.limit.to_numpy(), d.paid.to_numpy()
rng = np.random.default_rng(0); out = {}
for e, i in d.groupby(d.floodEvent.fillna("")).indices.items():      # positions in the full table
    if not e or len(i) < 600:
        continue
    r = {"n": len(i), "before": round(float(p[i].sum() / a[i].sum()), 2)}
    for k in (50, 200):
        err = []
        for _ in range(200):
            s = rng.permutation(i); f = storm_factor(p[s[:k]], a[s[:k]])
            if f["ok"]:
                err.append(abs(f["factor"] * p[s[k:]].sum() / a[s[k:]].sum() - 1))
        r[f"typical_error_after_{k}"] = round(float(np.median(err)), 3) if err else None
    out[e] = r
res = {"status": "exploratory", "events": out, "typical_error": {
    "before": round(float(np.median([abs(v["before"] - 1) for v in out.values()])), 3),
    **{f"after_{k}": round(float(np.median([v[f"typical_error_after_{k}"] for v in out.values()])), 3) for k in (50, 200)}},
    "limit": "Settled claims are drawn at random here. Real early settlements skew small."}
print(json.dumps(res, indent=1)); (ROOT / "outputs/forecast/claim_payment_calibration.json").write_text(json.dumps(res, indent=1))
