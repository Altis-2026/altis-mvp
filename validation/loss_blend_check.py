#!/usr/bin/env python3
"""EXPLORATORY (not pre-registered): start each storm from what earlier storms did, then let
settled claims take over. Every storm is predicted by a payment model and a starting
factor built from EARLIER years only. Writes outputs/forecast/loss_blend.json."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "validation")]
from claim_model_check import TERMS_UNKNOWN, claims  # noqa: E402
from pipeline import claim_model as cm  # noqa: E402

WIDEN = 1.3          # plain 80% ranges held only about 72% of the time, so they are widened
CACHE = ROOT / "outputs/forecast_cache/loss_blend.parquet"


def predictions():
    if CACHE.exists():
        return pd.read_parquet(CACHE)
    d, X = claims(2009, 2025); yr = pd.to_datetime(d.dateOfLoss).dt.year.to_numpy(); blind = X.copy(); blind[TERMS_UNKNOWN] = np.nan; out = []
    for y in range(2016, 2026):
        a, b = (yr < y) & (yr >= y - 8), yr == y; lim = d.limit.to_numpy()
        m = cm.fit(X[a], d.paid.to_numpy()[a], lim[a])
        out.append(pd.DataFrame({"y": y, "e": d.floodEvent.to_numpy()[b], "p": np.clip(m.predict(blind[b]), 0, 1) * lim[b], "a": d.paid.to_numpy()[b]}))
    r = pd.concat(out, ignore_index=True); r.to_parquet(CACHE); return r


def storms(r):
    r = r[r.e.fillna("") != ""]; g = {k: (x.p.to_numpy(), x.a.to_numpy()) for k, x in r.groupby(["y", "e"]) if len(x) >= 100}
    return {k: {"p": p, "a": a, "lf": np.log(a.sum() / p.sum()), "cv": np.sqrt(np.mean((a - a.sum() / p.sum() * p) ** 2)) / a.mean()} for k, (p, a) in g.items()}


def prior(s):
    lf = np.array([x["lf"] for x in s]); return {"mean": float(np.median(lf)), "sd": float(lf.std()), "claim_cv": float(np.median([x["cv"] for x in s])), "n_storms": len(s)}


def blend(pr, pred, paid):
    n = len(pred)
    if not n or pred.sum() <= 0:
        return np.exp(pr["mean"])
    w = pr["sd"] ** 2 / (pr["sd"] ** 2 + pr["claim_cv"] ** 2 / n)
    return np.exp(w * np.log(max(paid.sum(), 1) / pred.sum()) + (1 - w) * pr["mean"])


def main():
    S = storms(predictions()); rng = np.random.default_rng(0); rows = []; hit = []
    for (y, e), s in S.items():
        if y < 2020:
            continue
        pr = prior([v for k, v in S.items() if k[0] < y]); r = {"n": len(s["p"])}
        for n in (0, 10, 30, 50, 200):
            if len(s["p"]) < 2 * n:
                continue
            e1, e2 = [], []
            for _ in range(100 if n else 1):
                i = rng.permutation(len(s["p"])); j, k = i[:n], i[n:]; true = np.log(s["a"][k].sum() / s["p"][k].sum())
                f = np.log(blend(pr, s["p"][j], s["a"][j])); e1.append(abs(f - true)); sd = np.sqrt(1 / (1 / pr["sd"] ** 2 + n / pr["claim_cv"] ** 2)); hit.append((n, abs(f - true) < WIDEN * 1.2816 * sd))
                e2.append(abs((np.log(max(s["a"][j].sum(), 1) / s["p"][j].sum()) if n else 0) - true))
            r[f"blend{n}"], r[f"old{n}"] = np.mean(e1), np.mean(e2)
        rows.append(r)
    t = pd.DataFrame(rows); h = pd.DataFrame(hit, columns=["n", "ok"]).groupby("n").ok.mean()
    res = {"status": "exploratory", "storms_2020_2025": len(t), "typical_miss_pct": {str(n): {
        "settled_claims_only" if n else "no_correction": round(100 * float(np.expm1(t[f"old{n}"].median())), 1), "blend": round(100 * float(np.expm1(t[f"blend{n}"].median())), 1),
        "n_storms": int(t[f"blend{n}"].notna().sum()), "range_80_coverage": round(float(h[n]), 2)} for n in (0, 10, 30, 50, 200)},
        "prior": {**prior(list(S.values())), "widen": WIDEN}, "limit": "Settled claims are drawn at random here. Real early settlements skew small, which biases any factor low."}
    print(json.dumps(res, indent=1)); (ROOT / "outputs/forecast/loss_blend.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
