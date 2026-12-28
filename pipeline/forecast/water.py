"""Measured water: NOAA tide-gauge peaks and USGS daily river flow, per county and day.

  tide   metres above mean higher high water (MHHW), daily maximum of verified
         high waters, inverse-distance weighted over the 3 nearest gauges
         within 150 km, for counties within 60 km of the ocean
  river  daily mean flow divided by the gauge's own 2008-2018 99th percentile;
         a county takes the highest of its gauges
"""
from __future__ import annotations

import io
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests

from . import geography
from .sources import CACHE, counties, haversine_km

COOPS = "https://api.tidesandcurrents.noaa.gov"
NWIS = "https://waterservices.usgs.gov/nwis"
YEARS = range(2008, 2026)        # rivers
TIDE_YEARS = range(1996, 2026)
CLIM_END = "2018-12-31"
UA = {"User-Agent": "altis-forecast/1.0 (flood research)"}


def _get(url, tries=4, **params):
    for _ in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=150)
            if r.status_code in (200, 400, 404):
                return r.text if r.status_code == 200 else ""
        except requests.RequestException:
            pass
    return None


def fetch_tides():
    (CACHE / "tide").mkdir(exist_ok=True)
    s = requests.get(f"{COOPS}/mdapi/prod/webapi/stations.json", params={"type": "waterlevels"}, headers=UA, timeout=60).json()["stations"]
    s = pd.DataFrame([{"id": x["id"], "lat": x["lat"], "lon": x["lng"]} for x in s if x["tidal"]])
    s = s[(s.lat.between(24, 50)) & (s.lon.between(-126, -65))]
    s.to_csv(CACHE / "tide_stations.csv", index=False)

    def one(a):
        sid, y = a
        p = CACHE / "tide" / f"{sid}_{y}.csv"
        if p.exists():
            return
        t = _get(f"{COOPS}/api/prod/datagetter", begin_date=f"{y}0101", end_date=f"{y}1231", station=sid, product="high_low",
                 datum="MHHW", time_zone="gmt", units="metric", format="csv")
        if t is not None:
            p.write_text(t)
    with ThreadPoolExecutor(12) as ex:
        list(ex.map(one, [(i, y) for i in s.id for y in TIDE_YEARS]))


def fetch_rivers():
    (CACHE / "river").mkdir(exist_ok=True)
    sp = CACHE / "river_sites.csv"
    if not sp.exists():
        def state(st):
            t = _get(f"{NWIS}/site/", format="rdb", stateCd=st, siteType="ST", hasDataTypeCd="dv", parameterCd="00060",
                     startDT="2010-01-01", endDT="2024-06-01", siteOutput="expanded")
            d = pd.read_csv(io.StringIO(t), sep="\t", comment="#", dtype=str).iloc[1:]
            return d[["site_no", "state_cd", "county_cd", "drain_area_va"]]
        with ThreadPoolExecutor(8) as ex:
            d = pd.concat(ex.map(state, sorted(counties().state.unique())))
        d["fips"] = d.state_cd + d.county_cd; d["area"] = pd.to_numeric(d.drain_area_va, errors="coerce").fillna(0)
        # up to three per county, spread over basin size: largest, median, smallest
        pick = [g.sort_values("area").iloc[sorted({0, len(g) // 2, len(g) - 1})] for _, g in d.groupby("fips")]
        pd.concat(pick)[["site_no", "fips", "area"]].drop_duplicates("site_no").to_csv(sp, index=False)
    s = pd.read_csv(sp, dtype=str)

    def one(a):
        k, ids = a
        p = CACHE / "river" / f"{k:04d}.rdb"
        if p.exists():
            return
        t = _get(f"{NWIS}/dv/", format="rdb", sites=",".join(ids), startDT=f"{YEARS[0]}-01-01", endDT=f"{YEARS[-1]}-12-31",
                 parameterCd="00060", statCd="00003")
        if t is not None:
            p.write_text(t)
    ids = s.site_no.tolist()
    with ThreadPoolExecutor(10) as ex:
        list(ex.map(one, enumerate(ids[i:i + 10] for i in range(0, len(ids), 10))))


def tide_matrix(index) -> pd.DataFrame:
    """days x coastal counties, metres above MHHW (NaN where no gauge)."""
    st = pd.read_csv(CACHE / "tide_stations.csv", dtype={"id": str})
    ser = {}
    for sid in st.id:
        parts = []
        for p in sorted((CACHE / "tide").glob(f"{sid}_*.csv")):
            t = p.read_text()
            if t.startswith("Date Time") and "Error" not in t[:400]:
                d = pd.read_csv(io.StringIO(t), skipinitialspace=True)
                parts.append(pd.Series(pd.to_numeric(d.iloc[:, 1], errors="coerce").to_numpy(), index=pd.to_datetime(d.iloc[:, 0])))
        if parts:
            ser[sid] = pd.concat(parts).resample("1D").max().reindex(index)
    S = pd.DataFrame(ser); st = st.set_index("id").loc[S.columns]
    c = counties().merge(geography.build()[["fips", "coast_km"]], on="fips"); c = c[c.coast_km <= 60]
    D = haversine_km(c.lat.to_numpy()[:, None], c.lon.to_numpy()[:, None], st.lat.to_numpy()[None], st.lon.to_numpy()[None])
    out = {}
    X = S.to_numpy()
    for i, f in enumerate(c.fips):
        k = np.argsort(D[i])[:3]; k = k[D[i, k] <= 150]
        if len(k):
            w = 1 / np.maximum(D[i, k], 5); v = X[:, k]; ok = ~np.isnan(v)
            with np.errstate(invalid="ignore"):
                out[f] = np.nansum(v * w, 1) / np.where(ok.any(1), (ok * w).sum(1), np.nan)
    return pd.DataFrame(out, index=index).astype("float32")


def river_matrix(index) -> pd.DataFrame:
    """days x counties, highest flow ratio among the county's gauges."""
    s = pd.read_csv(CACHE / "river_sites.csv", dtype={"site_no": str, "fips": str}).set_index("site_no").fips
    cols = {}
    for p in sorted((CACHE / "river").glob("*.rdb")):
        site, val = None, []
        def flush():
            if site and len(val) > 700:
                q = pd.Series(dict(val)); q.index = pd.to_datetime(q.index)
                q = q[~q.index.duplicated()].reindex(index)
                ref = q.loc[:CLIM_END].quantile(0.99) if q.loc[:CLIM_END].notna().sum() > 700 else q.quantile(0.99)
                if ref > 0:
                    r = (q / ref).astype("float32"); f = s.get(site)
                    cols[f] = np.fmax(cols[f], r) if f in cols else r
        for line in p.read_text().splitlines():
            if line.startswith("agency_cd"):
                flush(); site, val = None, []
            elif line.startswith("USGS"):
                a = line.split("\t"); site = a[1]
                try:
                    val.append((a[2], float(a[3])))
                except (ValueError, IndexError):
                    pass
        flush()
    return pd.DataFrame(cols, index=index)


if __name__ == "__main__":
    {"tides": fetch_tides, "rivers": fetch_rivers}[sys.argv[1]]()
    print("done", sys.argv[1])
