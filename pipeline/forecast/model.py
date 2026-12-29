"""Claims forecast: trained models, storm totals with ranges, early-claims update.

Two claim-count models share one definition (LightGBM, Tweedie loss, claims per
policy in force, weight sqrt(policies)):
  observed   rain, cyclone track, tide gauges and river gauges after the event
  weather    rain and track only; used with FORECAST weather before landfall
Paid dollars = claims x a regional severity model fitted in 2018 dollars.
"""
from __future__ import annotations

import json
from functools import lru_cache

import numpy as np
import pandas as pd

from .dataset import FEATURES
from .sources import ROOT

OUT = ROOT / "outputs" / "forecast"
WATER = ["tide", "tide_ex", "surge_land", "river"]
WEATHER_FEATURES = [f for f in FEATURES if f not in WATER]
# surge features may only raise a forecast
INCREASING = {"sg_max", "sg_eta", "sg_flood", "sg_deep", "sg_wet", "sg_dep", "sg_levee", "p1", "p3", "p7", "ptot", "p3_ratio", "tc_wind", "hist_rate", "tide", "tide_ex", "surge_land", "river"}
PARAMS = dict(objective="tweedie", tweedie_variance_power=1.5, num_leaves=31, min_child_samples=200, learning_rate=0.04,
              feature_fraction=0.6, bagging_fraction=0.7, bagging_freq=1, lambda_l2=5, verbose=-1, seed=0, num_threads=4)
ROUNDS = 400
SEV_PARAMS = dict(objective="gamma", num_leaves=7, min_child_samples=100, learning_rate=0.04, feature_fraction=0.6,
                  bagging_fraction=0.7, bagging_freq=1, lambda_l2=5, verbose=-1, seed=0, num_threads=4)
SEV_ROUNDS = 150
MIN_STORM_POLICIES, MIN_STORM_PRED = 100_000, 100     # storms scored: chosen by exposure and forecast, never by outcome


@lru_cache(maxsize=1)
def cpi() -> dict:
    t = {}
    for line in (ROOT / "outputs" / "library" / "cpi_u.csv").read_text().splitlines()[1:]:
        d, _, v = line.partition(",")
        try:
            t.setdefault(int(d[:4]), []).append(float(v))
        except ValueError:
            continue
    return {y: float(np.mean(v)) for y, v in t.items()}


def deflator(year) -> np.ndarray:
    """Dollars of `year` per 2018 dollar."""
    c = cpi(); last = max(c)
    return np.array([c.get(int(y), c[last]) / c[2018] for y in np.atleast_1d(year)])


def fit_counts(d, feats):
    import lightgbm as lgb
    w = np.sqrt(d.pol.to_numpy(float))
    p = dict(PARAMS, monotone_constraints=[int(f in INCREASING) for f in feats])
    return lgb.train(p, lgb.Dataset(d[feats], d.claims.to_numpy(float) / d.pol.to_numpy(float), weight=w / w.mean()), ROUNDS)


def fit_severity(d, feats):
    import lightgbm as lgb
    d = d[(d.claims >= 3) & (d.paid > 0)]
    y = d.paid / d.claims / deflator(d.year)
    w = np.sqrt(d.claims)
    return lgb.train(SEV_PARAMS, lgb.Dataset(d[feats], y, weight=w / w.mean()), SEV_ROUNDS)


def predict(d, counts, severity, feats):
    n = counts.predict(d[feats]) * d.pol.to_numpy(float)
    return n, n * severity.predict(d[feats]) * deflator(d.year)


def storm_table(d, n, usd):
    """County rows -> one row per storm group."""
    g = pd.DataFrame({"group": d.group.to_numpy(), "name": d.tc_name.to_numpy(), "year": d.year.to_numpy(), "pol": d.pol.to_numpy(),
                      "pred": n, "pred_usd": usd,
                      **{k: d[k].to_numpy() for k in ("claims", "paid", "open3", "open7", "open14") if k in d}})
    agg = {k: "sum" for k in g.columns if k not in ("group", "name", "year")}
    return g.groupby("group").agg({"name": "first", "year": "first", **agg})


def scored(g):
    return g[(g.pol >= MIN_STORM_POLICIES) & (g.pred >= MIN_STORM_PRED)]


def logerr(actual, pred, c=20.0):
    return np.log((np.asarray(actual, float) + c) / (np.asarray(pred, float) + c))


def calibrate(g) -> dict:
    """Ranges and update constants from storms predicted out of fold."""
    r = logerr(g.claims, g.pred); u = logerr(g.paid, g.pred_usd, 1e5)
    out = {"n_storms": int(len(g)), "log_mean": float(np.median(r)), "log_sd": float(r.std()),
           "claims_q": {q: float(np.quantile(r, q)) for q in (0.05, 0.1, 0.5, 0.9, 0.95)},
           "usd_q": {q: float(np.quantile(u, q)) for q in (0.05, 0.1, 0.5, 0.9, 0.95)}, "reporting": {}}
    h = g[(g.year >= 2009) & (g.claims >= 200)]             # open dates are reliable from 2009
    for k in (3, 7, 14):
        f = np.log((h[f"open{k}"] + 5) / (h.claims + 20))
        out["reporting"][k] = {"log_share": float(np.median(f)), "log_sd": float(f.std()), "n": int(len(h))}
    return out


def _norm_grid(n, span=3.5):
    z = np.linspace(-span, span, n)
    return z, -0.5 * z ** 2


def update(pred, opened, day, cal):
    """Final claim count given the weather forecast and claims opened so far.

    Bayesian count model on a grid. Unknowns: the storm's true size relative to
    the forecast (M) and the share of claims reported by `day` (F); both have
    log-normal priors learned from past storms, and the opened count is Poisson.
    final = opened + claims still to come. Returns (best, low, high), 80% range.
    """
    rep = cal["reporting"]
    rep = rep[day] if day in rep else rep[str(day)]
    pred, opened = np.atleast_1d(np.asarray(pred, float)), np.atleast_1d(np.asarray(opened, float))
    zm, lm = _norm_grid(121, 4.5); zf, lf = _norm_grid(41)
    lM = (cal["log_mean"] + cal["log_sd"] * zm)[:, None]
    F = np.exp(np.minimum(rep["log_share"] + rep["log_sd"] * zf, np.log(0.995)))[None]
    prior = lm[:, None] + lf[None]
    out = np.zeros((3, len(pred)))
    for i, (p, o) in enumerate(zip(np.maximum(pred, 1e-6), opened)):
        N = p * np.exp(lM)                                   # true total under each hypothesis
        mu = N * F
        lw = prior + o * np.log(mu) - mu
        w = np.exp(lw - lw.max()); w /= w.sum()
        rest = (N * (1 - F)).ravel(); k = np.argsort(rest); cw = np.cumsum(w.ravel()[k]); rest = rest[k]
        med, lo, hi = (rest[min(np.searchsorted(cw, q), len(rest) - 1)] for q in (0.5, 0.1, 0.9))
        out[:, i] = o + med, o + max(0.0, lo - 1.2816 * np.sqrt(lo) * (lo < 30)), o + hi + 1.2816 * np.sqrt(hi) * (hi < 30)
    return out[0], out[1], out[2]


def oof(d, feats, k=6):
    """Out-of-fold predictions with whole storms held out."""
    from sklearn.model_selection import GroupKFold
    n, usd = np.zeros(len(d)), np.zeros(len(d))
    for a, b in GroupKFold(k).split(d, groups=d.group):
        tr = d.iloc[a]
        n[b], usd[b] = predict(d.iloc[b], fit_counts(tr, feats), fit_severity(tr, feats), feats)
    return n, usd


def save(name, counts, severity, cal, feats, meta):
    OUT.mkdir(parents=True, exist_ok=True)
    counts.save_model(str(OUT / f"{name}_counts.txt")); severity.save_model(str(OUT / f"{name}_severity.txt"))
    (OUT / f"{name}.json").write_text(json.dumps({"features": feats, "calibration": cal, **meta}, indent=1))


@lru_cache(maxsize=4)
def load(name):
    import lightgbm as lgb
    p = OUT / f"{name}.json"
    if not p.exists():
        return None
    return lgb.Booster(model_file=str(OUT / f"{name}_counts.txt")), lgb.Booster(model_file=str(OUT / f"{name}_severity.txt")), json.loads(p.read_text())
