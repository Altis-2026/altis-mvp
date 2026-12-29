"""Before-landfall inputs: weather forecasts exactly as they were issued.

  rain   NOAA GFS 0.25 degree run (Earth Engine archive, July 2015 onward),
         day 1-5 totals at county centres
  track  National Hurricane Center official forecast (ATCF a-deck, tech OFCL)
"""
from __future__ import annotations

import gzip
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests

from .sources import CACHE, counties

DAYS = 5
ATCF = "https://ftp.nhc.noaa.gov/atcf"


def gfs_rain(issue: pd.Timestamp) -> pd.DataFrame | None:
    """5 days x counties, mm, from the GFS run started at `issue` (UTC)."""
    p = CACHE / "gfs" / f"{issue:%Y%m%d%H}.pkl"
    if p.exists():
        return pd.read_pickle(p)
    from .geography import _init
    ee = _init()
    col = ee.ImageCollection("NOAA/GFS0P25").filter(ee.Filter.eq("creation_time", ee.Date(issue.isoformat()).millis()))
    n = 24 * DAYS // 6
    if col.filter(ee.Filter.inList("forecast_hours", list(range(6, 24 * DAYS + 1, 6)))).size().getInfo() < n:
        return None
    # each image holds the total of the 6 hours that end at it
    img = ee.Image.cat([col.filter(ee.Filter.inList("forecast_hours", [24 * d + h for h in (6, 12, 18, 24)]))
                        .select("total_precipitation_surface").sum().rename(f"d{d}") for d in range(DAYS)]).resample("bilinear")
    c = counties()

    def part(g):
        fc = ee.FeatureCollection([ee.Feature(ee.Geometry.Point([x.lon, x.lat]), {"f": x.fips}) for x in g.itertuples()])
        return [f["properties"] for f in img.reduceRegions(fc, ee.Reducer.first().forEachBand(img), 5000).getInfo()["features"]]
    with ThreadPoolExecutor(4) as ex:
        rows = [r for ps in ex.map(part, [c.iloc[i::4] for i in range(4)]) for r in ps]
    d = pd.DataFrame(rows).set_index("f")[[f"d{i}" for i in range(DAYS)]].T
    d.index = pd.date_range(issue.normalize(), periods=DAYS); d = d.astype("float32").clip(lower=0)
    p.parent.mkdir(parents=True, exist_ok=True); d.to_pickle(p)
    return d


def _deg(v):
    return int(v[:-1]) / 10 * (1 if v[-1] in "NE" else -1)


def _r34(a) -> float:
    """Largest 34-kt wind radius (nautical miles) on an ATCF line; NaN when not given."""
    if len(a) > 16 and a[11] == "34":
        v = [float(x) for x in a[13:17] if x]
        return max(v) if v and max(v) > 0 else np.nan
    return np.nan


def nhc_forecast(storm: str, issue: pd.Timestamp, active=False) -> pd.DataFrame | None:
    """Latest official forecast at or before `issue`, hourly: storm,name,t,lat,lon,wind,r34."""
    y = storm[4:]
    p = CACHE / "atcf" / f"a{storm.lower()}.dat"
    if not p.exists() or active:
        for u in ([] if active else [f"{ATCF}/archive/{y}/a{storm.lower()}.dat.gz"]) + [f"{ATCF}/aid_public/a{storm.lower()}.dat.gz"]:
            r = requests.get(u, timeout=60, headers={"User-Agent": "altis-forecast/1.0"})
            if r.status_code == 200:
                p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(gzip.decompress(r.content)); break
        else:
            return None
    rows = {}
    for line in p.read_text(errors="ignore").splitlines():
        a = [x.strip() for x in line.split(",")]
        if len(a) > 8 and a[4] == "OFCL" and a[6] and a[7]:
            t0 = pd.to_datetime(a[2], format="%Y%m%d%H")
            k = (t0, int(a[5])); r = _r34(a)          # one line per wind radius: keep the 34-kt one
            rows[k] = (_deg(a[6]), _deg(a[7]), float(a[8] or 0), r if np.isfinite(r) else rows.get(k, (0, 0, 0, np.nan))[3])
    runs = sorted({t for t, _ in rows if t <= issue and t >= issue - pd.Timedelta(hours=18)})
    if not runs:
        return None
    t0 = runs[-1]
    g = pd.DataFrame([(t0 + pd.Timedelta(hours=h), *v) for (t, h), v in sorted(rows.items()) if t == t0 and v[0]],
                     columns=["t", "lat", "lon", "wind", "r34"]).drop_duplicates("t").set_index("t")
    if len(g) < 2:
        return None
    g["r34"] = g.r34.ffill()                         # NHC gives no radii past day 3
    g = g.resample("1h").interpolate("time").reset_index()
    return g.assign(storm=storm, name=storm, r34=g.r34.fillna(0.0))


def forecast_rows(storm, issue, observed_rain, clim, active=False):
    """Feature rows for one storm from forecasts issued at `issue`; None if an input is missing."""
    from .dataset import assemble
    rain, trk = gfs_rain(issue), nhc_forecast(storm, issue, active)
    if rain is None or trk is None:
        return None
    past = observed_rain.loc[issue.normalize() - pd.Timedelta(days=100):issue.normalize() - pd.Timedelta(days=1)]
    full = pd.concat([past, rain[past.columns.intersection(rain.columns)]]).astype("float32")
    full = full.dropna(axis=1, how="all").fillna(0); full.index = full.index.astype("datetime64[ns]")
    ep = assemble(full, trk, issue.normalize(), full.index[-1], None, clim)
    return ep if ep.empty else ep[ep.storm == storm]
