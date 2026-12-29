"""Live claims forecast for an active Atlantic storm, refreshed each day.

  rain so far   NOAA nClimGrid-Daily; days it has not published yet are filled
                with the first 24 hours of each day's GFS run
  rain ahead    latest 00 UTC GFS run, 5 days
  track         NHC positions so far + the current official forecast
  surge         the Hurricane Center's surge forecast when published, else our physics
The headline uses the surge model; the rain-and-wind-only number is given beside it. Ranges come from forecasts issued
before landfall in the locked test, which are wide: see `lead_quantiles`.
"""
from __future__ import annotations

import gzip
import json
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import numpy as np
import pandas as pd
import requests

from . import dataset, lead, model as M, surge
from .sources import CACHE, LIVE, NCG, counties, parse_ncg

UA = {"User-Agent": "altis-forecast/1.0"}


@lru_cache(maxsize=1)
def county_meta() -> pd.DataFrame:
    return pd.read_csv(LIVE / "counties.csv.gz", dtype={"fips": str}).set_index("fips")


@lru_cache(maxsize=1)
def county_shapes() -> dict:
    return json.loads(gzip.decompress((LIVE / "county_shapes.json.gz").read_bytes()))


def county_of(lat, lon):
    """County FIPS for a point; None when it is far from every county."""
    from backend.event_watch import in_any
    best, gap = None, 0.15                     # simplified coastlines: accept points just offshore
    for f, (box, rings) in _boxes().items():
        if box[0] - gap <= lon <= box[2] + gap and box[1] - gap <= lat <= box[3] + gap:
            if in_any(lon, lat, rings):
                return f
            for r in rings:
                d = min((x - lon) ** 2 + (y - lat) ** 2 for x, y in r) ** 0.5
                if d < gap:
                    best, gap = f, d
    return best


@lru_cache(maxsize=1)
def _boxes():
    return {f: ((min(p[0] for r in rs for p in r), min(p[1] for r in rs for p in r),
                 max(p[0] for r in rs for p in r), max(p[1] for r in rs for p in r)), rs) for f, rs in county_shapes().items()}


def recent_rain(issue: pd.Timestamp) -> pd.DataFrame:
    """Observed county rain for about 100 days before `issue`; raises if NOAA is unreachable."""
    c = counties(); st2 = dict(zip(c.state, c.fips.str[:2]))
    months = pd.period_range(issue - pd.Timedelta(days=100), issue - pd.Timedelta(days=1), freq="M")

    def one(m):
        for kind in ("scaled", "prelim"):
            p = CACHE / "live" / f"{m.year}{m.month:02d}-{kind}.csv"
            if p.exists() and (kind == "scaled" or time.time() - p.stat().st_mtime < 6 * 3600):
                return p
            r = requests.get(f"{NCG}/{m.year}/prcp-{m.year}{m.month:02d}-cty-{kind}.csv", timeout=60, headers=UA)
            if r.status_code == 200:
                p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(r.content); return p
        return None
    with ThreadPoolExecutor(4) as ex:
        parts = [parse_ncg(p, st2) for p in ex.map(one, months) if p]
    if not parts:
        raise RuntimeError("no recent NOAA county rain available")
    d = pd.concat(parts, axis=1).T.astype("float32"); d.index = pd.to_datetime(d.index)
    d = d.loc[:issue.normalize() - pd.Timedelta(days=1)].dropna(how="all")
    miss = [x for x in pd.date_range(d.index[-1] + pd.Timedelta(days=1), issue.normalize() - pd.Timedelta(days=1))][-15:]
    with ThreadPoolExecutor(4) as ex:
        fill = [g.iloc[[0]] for g in ex.map(lead.gfs_rain, miss) if g is not None]
    return pd.concat([d, *fill]).reindex(columns=d.columns)


def track_so_far(storm: str, until: pd.Timestamp) -> pd.DataFrame | None:
    """NHC working best track (6-hourly positions) up to `until`."""
    y = storm[4:]
    for u in (f"{lead.ATCF}/btk/b{storm.lower()}.dat", f"{lead.ATCF}/archive/{y}/b{storm.lower()}.dat.gz"):
        r = requests.get(u, timeout=60, headers=UA)
        if r.status_code != 200:
            continue
        txt = gzip.decompress(r.content).decode("latin1") if u.endswith(".gz") else r.text
        return parse_best_track(txt, until)
    return None


def parse_best_track(txt: str, until: pd.Timestamp) -> pd.DataFrame:
    """ATCF b-deck text -> one row per fix: t, lat, lon, wind, r34."""
    rows = {}
    for line in txt.splitlines():
        a = [x.strip() for x in line.split(",")]
        if len(a) > 8 and a[6] and a[7]:
            t = pd.to_datetime(a[2], format="%Y%m%d%H"); r = lead._r34(a)
            if t not in rows:
                rows[t] = [t, lead._deg(a[6]), lead._deg(a[7]), float(a[8] or 0), 0.0]
            if np.isfinite(r):
                rows[t][4] = r
    d = pd.DataFrame(list(rows.values()), columns=["t", "lat", "lon", "wind", "r34"])
    return d[d.t <= until]


def full_track(storm: str, now: pd.Timestamp, active: bool):
    f = lead.nhc_forecast(storm, now, active)
    if f is None:
        return None
    k = ["t", "lat", "lon", "wind", "r34"]
    past = track_so_far(storm, f.t.min() - pd.Timedelta(hours=1))
    d = pd.concat([past[k], f[k]]) if past is not None and len(past) else f[k]
    d = d.drop_duplicates("t").set_index("t").sort_index().resample("1h").interpolate("time").reset_index()
    return d.assign(storm=storm, name=storm)


def band(pred, q):
    """80% range for a forecast count, including the chance element of small counts."""
    lo, hi = pred * np.exp(float(q["0.1"])), pred * np.exp(float(q["0.9"]))
    return max(0.0, lo - 1.2816 * np.sqrt(lo)), hi + 1.2816 * np.sqrt(hi)


def forecast(storm: str, now: pd.Timestamp | None = None, active: bool = True) -> dict:
    """County claims forecast for one storm as of `now` (UTC)."""
    now = now or pd.Timestamp.now("UTC").tz_localize(None)
    loaded, plain = M.load("surge"), M.load("weather")
    if loaded is None or plain is None:
        return {"available": False, "reason": "The forecast model is not installed."}
    counts, severity, meta = loaded
    issue = rain = None
    for back in (0, 1):
        issue = now.normalize() - pd.Timedelta(days=back); rain = lead.gfs_rain(issue)
        if rain is not None:
            break
    if rain is None:
        return {"available": False, "reason": "NOAA's rain forecast for today is not in the archive yet."}
    trk = full_track(storm, now, active)
    if trk is None:
        return {"available": False, "reason": "NHC has not issued an official track forecast for this storm yet."}
    past = recent_rain(issue)
    full = pd.concat([past, rain[past.columns.intersection(rain.columns)]]).astype("float32")
    full = full.dropna(axis=1, how="all").fillna(0); full.index = full.index.astype("datetime64[ns]")
    ep = dataset.assemble(full, trk, issue - pd.Timedelta(days=7), full.index[-1], None, county_meta().clim)
    ep = ep[ep.storm == storm] if len(ep) else ep
    base = {"available": True, "storm_id": storm, "weather_run": f"{issue:%Y-%m-%d} 00 UTC", "generated": now.isoformat()[:16] + "Z"}
    if not len(ep):
        return {**base, "total": 0, "low": 0, "high": 0, "counties": [], "policies": 0,
                "note": "The current forecast track does not bring this storm within 300 km of a US county."}
    sg, source = surge.forecast_features(storm, issue, trk)
    ep = surge.attach(ep, sg)
    dry = float((plain[0].predict(ep[plain[2]["features"]]) * ep.pol.to_numpy(float)).sum() * np.exp(plain[2]["calibration"]["log_mean"]))
    ep = ep.assign(n=M.predict(ep, counts, severity, meta["features"])[0] * np.exp(meta["calibration"]["log_mean"]))
    g = ep.groupby("fips").agg(claims=("n", "sum"), policies=("pol", "max"), wind=("tc_wind", "max"), rain=("ptot", "max"),
                               dist=("tc_dist", "min"), surge=("sg_max", "max")).sort_values("claims", ascending=False)
    lo, hi = band(g.claims.sum(), meta["lead_quantiles"])
    names = county_meta()
    return {**base, "total": round(float(g.claims.sum())), "low": round(lo), "high": round(hi), "policies": int(g.policies.sum()),
            "without_surge": round(dry), "surge_source": source,
            "counties": [{"fips": f, "name": f"{names.name[f]}, {names.state[f]}", "claims": round(float(r.claims), 1),
                          "policies": int(r.policies), "rate": round(float(r.claims / r.policies), 5), "rain_mm": round(float(r.rain)), "surge_m": round(float(r.surge), 1),
                          "closest_km": round(float(r.dist))} for f, r in g.iterrows()]}


def shapes_geojson(rows: list, key="claims") -> dict:
    """Forecast counties as map polygons."""
    s = county_shapes()
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {k: v for k, v in r.items()}, "geometry": {"type": "MultiPolygon", "coordinates": [[ring] for ring in s[r["fips"]]]}}
        for r in rows if r["fips"] in s and r[key] >= 0.5]}
