#!/usr/bin/env python3
"""Train and test the compact water model. Protocol: docs/PREREG_WATER.md.

  water_model_check.py fit   --data DIR    train + choose on validation chips only
  water_model_check.py test  --data DIR    score once on test and Bolivia
  water_model_check.py houses              score once on 5,998 labelled structures (Earth Engine)"""
import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "validation"), str(ROOT / "pipeline")]
from pipeline import water_model as wm  # noqa: E402
from s1f11_benchmark import load_chip, read_split, scores, summarize  # noqa: E402

OUT = ROOT / "outputs" / "water_model_check.json"


def chip(a):
    data, row, n = a
    x, y = load_chip(data, *row); F = wm.features(x[0], x[1]).reshape(-1, len(wm.FEATURES)); y = y.ravel()
    ok = np.flatnonzero((y >= 0) & np.isfinite(F[:, :3]).all(1))
    if n:                                                    # half water, half land where possible
        rng = np.random.default_rng(sum(map(ord, row[0]))); w, d = ok[y[ok] == 1], ok[y[ok] == 0]
        ok = np.r_[rng.permutation(w)[:n], rng.permutation(d)[:n]]
        return F[ok], y[ok]
    return F, np.where(np.isfinite(F[:, :3]).all(1), y, -1)


def split(data, name, n=0):
    with ProcessPoolExecutor(4) as ex:
        return list(ex.map(chip, [(data, r, n) for r in read_split(data, f"flood_{name}_data")], chunksize=4))


def fit(data):
    import lightgbm as lgb
    P = split(data, "train", 1500); X, y = np.concatenate([p[0] for p in P]), np.concatenate([p[1] for p in P])
    V = split(data, "valid"); best = None
    par = dict(objective="binary", num_leaves=15, min_child_samples=500, learning_rate=0.12, feature_fraction=0.7, bagging_fraction=0.7, bagging_freq=1, lambda_l2=10, verbose=-1, seed=0, num_threads=4)
    b = lgb.train(par, lgb.Dataset(X, y), 80)
    for trees in (20, 40, 60, 80):
        pv = [b.predict(f, num_iteration=trees) for f, _ in V]
        for c in np.arange(.3, .96, .05):
            tp, fp, fn, _ = np.sum([scores(p >= c, t) for p, (_, t) in zip(pv, V)], 0); iou = tp / (tp + fp + fn)
            if best is None or iou > best[0] + (0.002 if trees > best[1] else 0):      # fewer trees unless clearly better
                best = (iou, trees, float(round(c, 2)))
    b = lgb.train(par, lgb.Dataset(X, y), best[1]); m = wm.compact(b, best[2], {"trained_on": "Sen1Floods11 train split, 252 chips", "valid_iou": round(best[0], 4)})
    wm.MODEL.write_text(json.dumps(m, separators=(",", ":")))
    s = X[:: max(1, len(X) // 20000)]; gap = np.abs(wm.score(m, s) - b.predict(s)).max()
    print("train px", len(X), "| valid IoU, trees, cut-off", best, "| export gap", gap, "| KB", wm.MODEL.stat().st_size // 1024); assert gap < 1e-3


def test(data):
    o = json.loads(OUT.read_text()) if OUT.exists() else {}
    assert "chips" not in o, "already scored"
    m = wm.load(); rng = np.random.default_rng(0); base = json.loads((ROOT / "outputs/s1f11_benchmark.json").read_text())["pipeline_guarded_otsu"]["results"]
    res = {s: summarize([scores(wm.score(m, f) >= m["cutoff"], t) for f, t in split(data, s)], rng) for s in ("test", "bolivia")}
    o["chips"] = {"learned": res, "guarded_threshold": {s: base[s] for s in res}, "W1": all(res[s]["iou"] >= base[s]["iou"] for s in res)}
    OUT.write_text(json.dumps(o, indent=1)); print(json.dumps(o["chips"], indent=1))


def houses(_):
    """Share of each labelled structure's 50 m circle the model maps as flood water."""
    import ee
    import pandas as pd
    from concurrent.futures import ThreadPoolExecutor
    from backend.live_pipeline import init_ee
    init_ee()
    o = json.loads(OUT.read_text()); assert "houses" not in o, "already scored"; o["houses"] = {}
    import config
    for ev, cfg in (("brazos", config.BRAZOS), ("harvey", config.HARVEY)):
        d = pd.read_csv(ROOT / f"outputs/extent_check_{ev}.csv"); det = json.loads((ROOT / f"outputs/extent_check_{ev}.json").read_text())["detector"]
        img = wm.ee_flood(cfg["bbox"], cfg["post_start"], cfg["post_end"], det["sar_orbit_pass"])

        def part(q):
            fc = ee.FeatureCollection([ee.Feature(ee.Geometry.Point([r.longitude, r.latitude]).buffer(50), {"i": r.property_id}) for r in q.itertuples()])
            return [(f["properties"]["i"], f["properties"].get("mean")) for f in img.reduceRegions(fc, ee.Reducer.mean(), 10, tileScale=8).getInfo()["features"]]
        with ThreadPoolExecutor(8) as ex:
            v = dict(x for r in ex.map(part, [g.iloc[i:i + 25] for _, g in d.groupby([(d.latitude * 40).round(), (d.longitude * 40).round()]) for i in range(0, len(g), 25)]) for x in r)
        w = d.property_id.map(v).astype(float); t = d.truth_flooded.astype(bool); hit = w.fillna(0) >= .10; ship = d.max_depth_ft > .1; tp = int((hit & t).sum())
        o["houses"][ev] = {"n": len(d), "measured": int(w.notna().sum()), "flagged": int(hit.sum()), "flooded_found": tp, "flooded_total": int(t.sum()), "precision": round(tp / max(hit.sum(), 1), 3),
                           "base_rate": round(float(t.mean()), 3), "lift": round(tp / max(hit.sum(), 1) / float(t.mean()), 2), "shipped_found": int((ship & t).sum()), "shipped_flagged": int(ship.sum())}
    h = o["houses"].values(); o["decision"] = {"W1": o["chips"]["W1"], "G1": all(x["lift"] >= 1.2 for x in h), "G2": all(x["flooded_found"] > x["shipped_found"] for x in h)}
    OUT.write_text(json.dumps(o, indent=1)); print(json.dumps({"houses": o["houses"], "decision": o["decision"]}, indent=1))


if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("step", choices=["fit", "test", "houses"]); a.add_argument("--data", type=Path, default=None); a = a.parse_args()
    {"fit": fit, "test": test, "houses": houses}[a.step](a.data)
