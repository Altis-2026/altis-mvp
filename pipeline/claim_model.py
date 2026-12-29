"""Per-claim building payment model (LightGBM on settled NFIP claims).

Predicts the payment as a share of the building limit from water depth, the
building and whatever policy terms are known. Trained with random feature
drop-out so it stays reliable when a carrier's file lacks fields.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
MODEL, META = ROOT / "outputs" / "forecast" / "claim_payment.txt", ROOT / "outputs" / "forecast" / "claim_payment.json"
FEATURES = ["int_in", "ext_in", "log_acv", "log_rc", "log_limit", "acv_rc", "itv", "rc_basis", "deductible", "occupancy",
            "basement", "floors", "elevated", "post_firm", "primary", "zone", "age"]
# groups that go missing together in real files, with the drop-out rate used in training
DROP = [(["int_in"], .3), (["ext_in"], .2), (["log_acv", "acv_rc"], .4), (["log_rc", "acv_rc", "itv"], .4), (["deductible"], .4),
        (["rc_basis"], .3), (["zone"], .4), (["post_firm", "primary"], .4), (["floors"], .2), (["elevated"], .2), (["basement"], .2), (["age"], .3)]
PARAMS = dict(objective="l2", num_leaves=31, min_child_samples=300, learning_rate=.05, feature_fraction=.6, bagging_fraction=.7,
              bagging_freq=1, verbose=-1, seed=0, num_threads=4,
              monotone_constraints=[int(f in ("int_in", "ext_in")) for f in FEATURES])
ROUNDS = 400


def drop_fields(X, seed):
    r = np.random.default_rng(seed); X = X.copy()
    for cols, p in DROP:
        X.loc[r.random(len(X)) < p, cols] = np.nan
    keep = (X.int_in.notna() | X.ext_in.notna()).to_numpy()
    return X[keep], keep


def fit(X, paid, limit):
    import lightgbm as lgb
    y, w = np.clip(paid / limit, 0, 1), limit / limit.mean()
    parts = [(X, y, w)]
    for s in (1, 2):
        a, k = drop_fields(X, s); parts.append((a, y[k], w[k]))
    X, y, w = pd.concat([p[0] for p in parts]), np.concatenate([p[1] for p in parts]), np.concatenate([p[2] for p in parts])
    return lgb.train(PARAMS, lgb.Dataset(X, y, weight=w), ROUNDS)


@lru_cache(maxsize=1)
def _load():
    import lightgbm as lgb
    return (lgb.Booster(model_file=str(MODEL)), json.loads(META.read_text())) if MODEL.exists() and META.exists() else (None, None)


def row(depth_ground_ft=None, depth_floor_ft=None, limit=None, acv=None, rc=None, valuation=None, deductible=None, residential=True,
        basement=None, floors=None, elevated=None, zone=None, age=None) -> dict:
    """Feature row from product fields; anything unknown stays missing."""
    nan = float("nan")
    num = lambda v: float(v) if v not in (None, "") else nan  # noqa: E731
    d = lambda v: num(v) * 12 if v is not None and float(v) > 0 else nan  # noqa: E731
    acv, rc, limit = num(acv), num(rc), float(limit)
    z = str(zone or "").upper()[:1]
    return {"int_in": d(depth_floor_ft), "ext_in": d(depth_ground_ft), "log_acv": np.log(acv) if acv > 0 else nan,
            "log_rc": np.log(rc) if rc > 0 else nan, "log_limit": np.log(limit), "acv_rc": acv / rc if acv > 0 and rc > 0 else nan,
            "itv": min(limit / rc, 3) if rc > 0 else nan, "rc_basis": {"RCV": 1.0, "ACV": 0.0}.get(str(valuation or "").upper(), nan),
            "deductible": num(deductible), "occupancy": 1.0 if residential else 6.0, "basement": num(basement), "floors": num(floors),
            "elevated": num(elevated), "post_firm": nan, "primary": nan, "zone": {"V": 2.0, "A": 1.0}.get(z, 0.0 if z else nan), "age": num(age)}


def predict_payment(**kw):
    """Expected building payment in dollars, or None when it cannot be computed."""
    m, _ = _load()
    if m is None or not kw.get("limit") or float(kw["limit"]) <= 0:
        return None
    r = row(**kw)
    if np.isnan(r["int_in"]) and np.isnan(r["ext_in"]):
        return None
    return float(np.clip(m.predict(pd.DataFrame([r])[FEATURES])[0], 0, 1) * float(kw["limit"]))
