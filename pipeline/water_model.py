"""Compact learned water detector for Sentinel-1, trained offline and run in Earth Engine.

Gradient-boosted trees on backscatter (dB) and local texture, trained on the
Sen1Floods11 hand labels (CC BY 4.0). The same trees are evaluated by LightGBM in
tests and by an Earth Engine expression in the live analysis.
Protocol and results: docs/PREREG_WATER.md.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np

MODEL = Path(__file__).resolve().parent.parent / "outputs" / "water_model.json"
WINDOWS = (3, 7, 15)
FEATURES = ["vv", "vh", "ratio"] + [f"{b}_{s}{k}" for k in WINDOWS for b in ("vv", "vh") for s in ("mean", "std")]


def features(vv, vh) -> np.ndarray:
    """rows x cols x features, from 10 m dB arrays (NaN = no data)."""
    from scipy.ndimage import uniform_filter
    out = [vv, vh, vv - vh]
    for k in WINDOWS:
        for a in (vv, vh):
            ok = np.isfinite(a); z = np.where(ok, a, 0).astype("float64")
            n = uniform_filter(ok.astype("float64"), k, mode="constant")
            with np.errstate(invalid="ignore", divide="ignore"):
                m = uniform_filter(z, k, mode="constant") / n; q = uniform_filter(z * z, k, mode="constant") / n
                out += [m, np.sqrt(np.maximum(q - m * m, 0))]
    return np.stack(out, -1).astype("float32")


def compact(booster, cutoff, meta) -> dict:
    """LightGBM booster -> plain nested trees: [feature, threshold, left, right] or a leaf value."""
    def walk(n):
        if "leaf_value" in n:
            return round(n["leaf_value"], 9)
        assert n["decision_type"] == "<="
        return [n["split_feature"], round(n["threshold"], 9), walk(n["left_child"]), walk(n["right_child"])]
    return {"features": FEATURES, "cutoff": cutoff, "trees": [walk(t["tree_structure"]) for t in booster.dump_model()["tree_info"]], **meta}


@lru_cache(maxsize=1)
def load() -> dict:
    return json.loads(MODEL.read_text())


def score(m: dict, X: np.ndarray) -> np.ndarray:
    """Water probability for rows of features, from the exported trees."""
    def ev(t, i, out):
        if not isinstance(t, list):
            out[i] += t; return
        go = X[i, t[0]] <= t[1]
        ev(t[2], i[go], out); ev(t[3], i[~go], out)
    s = np.zeros(len(X)); i = np.arange(len(X))
    for t in m["trees"]:
        ev(t, i, s)
    return 1 / (1 + np.exp(-s))


def ee_water(vv, vh, m: dict | None = None):
    """Earth Engine image: 1 where the model sees water. Inputs in dB, native 10 m."""
    import ee
    m = m or load()
    bands = [vv.rename("vv"), vh.rename("vh"), vv.subtract(vh).rename("ratio")]
    for k in WINDOWS:
        kern = ee.Kernel.square(k // 2, "pixels")
        for b, img in (("vv", vv), ("vh", vh)):
            r = img.rename("x").reduceNeighborhood(ee.Reducer.mean().combine(ee.Reducer.stdDev(), sharedInputs=True), kern)
            bands += [r.select(0).rename(f"{b}_mean{k}"), r.select(1).rename(f"{b}_std{k}")]
    X = ee.Image.cat(bands)

    def text(t):
        return f"({t})" if not isinstance(t, list) else f"((b({t[0]})<={t[1]})?{text(t[2])}:{text(t[3])})"
    total = ee.Image(0)
    for a in range(0, len(m["trees"]), 10):                       # short expressions parse reliably
        total = total.add(X.expression("+".join(text(t) for t in m["trees"][a:a + 10])))
    return total.multiply(-1).exp().add(1).pow(-1).gte(m["cutoff"]).rename("learned_water")


def ee_flood(bbox, start, end, orbit_pass):
    """Flood water in any pass between two dates: model water that is neither permanent water nor
    steep ground. Each scene is classified on its own, because the model learned single scenes."""
    import ee
    m = load(); box = ee.Geometry.Rectangle(bbox)
    col = (ee.ImageCollection("COPERNICUS/S1_GRD").filterBounds(box).filterDate(start, end).filter(ee.Filter.eq("instrumentMode", "IW"))
           .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VH")).filter(ee.Filter.eq("orbitProperties_pass", orbit_pass)))
    wet = col.map(lambda i: ee_water(ee.Image(i).select("VV"), ee.Image(i).select("VH"), m)).max()
    permanent = ee.Image("JRC/GSW1_4/GlobalSurfaceWater").select("occurrence").unmask(0).gte(50)
    flat = ee.Terrain.slope(ee.Image("NASA/NASADEM_HGT/001").select("elevation")).lt(5)
    return wet.And(permanent.Not()).And(flat).rename("learned_flood")
