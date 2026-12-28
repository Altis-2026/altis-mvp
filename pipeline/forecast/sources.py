"""Raw inputs for the claims forecast (all free, public).

  claims    OpenFEMA NfipClaims v3 (bulk parquet, about 2.7M settled claims)
  policies  OpenFEMA NfipPolicies v3 (bulk parquet, about 75M policy terms)
  rain      NOAA nClimGrid-Daily county averages (mm/day, about 3,100 counties)
  tracks    NOAA HURDAT2 Atlantic best tracks
Everything is cached under outputs/forecast_cache (git-ignored).
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent.parent
CACHE = Path(os.environ.get("FORECAST_CACHE") or ROOT / "outputs" / "forecast_cache")
LIVE = ROOT / "outputs" / "forecast"        # small files shipped with the server
FEMA = "https://www.fema.gov/about/reports-and-data/openfema/v3"
NCG = "https://www.ncei.noaa.gov/data/nclimgrid-daily/access/averages"
HURDAT = "https://www.nhc.noaa.gov/data/hurdat/hurdat2-1851-2025-02272026.txt"
GAZ = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2020_Gazetteer/2020_Gaz_counties_national.zip"
FIRST_YEAR = 1996


def download(last_year=2025):
    """Fetch anything missing (about 1.3 GB)."""
    (CACHE / "ncg").mkdir(parents=True, exist_ok=True)
    jobs = [(f"{FEMA}/NfipClaimsV3.parquet", CACHE / "claims.parquet"),
            (f"{FEMA}/NfipPoliciesV3.parquet", CACHE / "policies.parquet"),
            (HURDAT, CACHE / "hurdat2.txt"), (GAZ, CACHE / "gaz.zip")]
    jobs += [(f"{NCG}/{y}/prcp-{y}{m:02d}-cty-scaled.csv", CACHE / "ncg" / f"{y}{m:02d}.csv")
             for y in range(FIRST_YEAR, last_year + 1) for m in range(1, 13)]
    for url, path in jobs:
        if not path.exists():
            subprocess.run(["curl", "-sfL", "--retry", "5", "-o", str(path), url], check=True)


def counties() -> pd.DataFrame:
    if not (CACHE / "gaz.zip").exists() and (LIVE / "counties.csv.gz").exists():
        return pd.read_csv(LIVE / "counties.csv.gz", dtype={"fips": str}).drop(columns=["name", "clim"])
    g = pd.read_csv(CACHE / "gaz.zip", sep="\t", dtype={"GEOID": str})
    g.columns = [c.strip() for c in g.columns]
    g = g[~g.USPS.isin(["AK", "HI", "PR"])]
    return pd.DataFrame({"fips": g.GEOID, "state": g.USPS, "lat": g.INTPTLAT.astype(float),
                         "lon": g.INTPTLONG.astype(float),
                         "water_share": g.AWATER / (g.AWATER + g.ALAND), "land_km2": g.ALAND / 1e6})


def parse_ncg(path, st2fips) -> pd.DataFrame:
    """One month file -> long frame fips, date, mm. NCEI uses its own state
    numbers, so the state comes from the 'TX: Harris' label."""
    rows = []
    y, m = int(path.stem[:4]), int(path.stem[4:6])
    ndays = pd.Period(f"{y}-{m:02d}").days_in_month
    for line in path.read_text().splitlines():
        p = line.split(",")
        st = p[2].split(":")[0].strip()
        if st not in st2fips:
            continue
        rows.append([st2fips[st] + p[1][-3:]] + [float(v) for v in p[-31:][:ndays]])
    w = pd.DataFrame(rows, columns=["fips"] + list(pd.date_range(f"{y}-{m:02d}-01", periods=ndays))).drop_duplicates("fips")
    w = w.set_index("fips")
    return w.where(w >= 0)          # -999.99 marks missing days


def rain_matrix(last="202512") -> pd.DataFrame:
    """days x counties, mm."""
    pq = CACHE / f"rain_{last}.parquet"
    if pq.exists():
        return pd.read_parquet(pq)
    c = counties()
    st2 = dict(zip(c.state, c.fips.str[:2]))
    files = sorted(f for f in (CACHE / "ncg").glob("*.csv") if f.stem <= last)
    m = pd.concat([parse_ncg(f, st2) for f in files], axis=1).T.astype("float32")
    m.index = pd.to_datetime(m.index)
    m.to_parquet(pq)
    return m


def tracks(first_year=FIRST_YEAR) -> pd.DataFrame:
    """HURDAT2 fixes interpolated to hourly: storm, name, t, lat, lon, wind, r34."""
    out, cur = [], None
    for line in (CACHE / "hurdat2.txt").read_text().splitlines():
        p = [x.strip() for x in line.split(",")]
        if re.match(r"^[A-Z]{2}\d{6}$", p[0]):
            cur = (p[0], p[1]) if int(p[0][4:]) >= first_year else None
        elif cur and len(p) > 12:
            la = float(p[4][:-1]) * (1 if p[4][-1] == "N" else -1)
            lo = float(p[5][:-1]) * (-1 if p[5][-1] == "W" else 1)
            r34 = max([float(v) for v in p[8:12]] + [0])
            out.append((cur[0], cur[1], pd.Timestamp(f"{p[0]} {p[1]}"), la, lo, max(float(p[6]), 0), max(r34, 0)))
    d = pd.DataFrame(out, columns=["storm", "name", "t", "lat", "lon", "wind", "r34"])
    parts = []
    for (s, n), g in d.groupby(["storm", "name"]):
        g = g.drop_duplicates("t").set_index("t")[["lat", "lon", "wind", "r34"]].resample("1h").interpolate("time")
        parts.append(g.reset_index().assign(storm=s, name=n))
    return pd.concat(parts, ignore_index=True)


def haversine_km(la1, lo1, la2, lo2):
    la1, lo1, la2, lo2 = map(np.radians, (la1, lo1, la2, lo2))
    a = np.sin((la2 - la1) / 2) ** 2 + np.cos(la1) * np.cos(la2) * np.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * np.arcsin(np.sqrt(a))
