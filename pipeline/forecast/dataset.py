"""County x storm-episode table for the claims forecast.

A row exists because of the WEATHER (heavy rain or a nearby tropical cyclone),
never because claims happened, so episodes with zero claims are included.
Every feature is knowable when the episode ends: rain and track observed,
policies in force before it, and the county's claims from EARLIER years only.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import exposure, geography, water
from .sources import CACHE, LIVE, counties, haversine_km, rain_matrix, tracks

RAIN_TRIGGER_MM = 50.0        # county-average rain over 3 days
TC_KM, TC_KT = 300.0, 34.0    # tropical-storm-force cyclone centre within 300 km
GAP_DAYS = 2                  # trigger days this close belong to one episode
CLAIM_PRE, CLAIM_POST = 1, 7  # days around the episode in which losses count
MIN_POLICIES = 50
CLIM_END = "2018-12-31"       # rainfall climatology never sees the test years

FEATURES = ["p1", "p3", "p7", "ptot", "days", "ante30", "ante90", "p3_ratio", "nb_p3", "nb_p14", "month",
            "tc_wind", "tc_dist", "tc_vmax", "tc_speed", "tc_right", "tc_hours",
            "tide", "tide_ex", "surge_land", "river",
            "lt2", "lt4", "lt8", "elev", "slope", "built", "coast_km", "water_share", "land_km2",
            "log_pol", "pol_km2", "sfha", "vzone", "post", "elevated", "mean_cov",
            "hist_rate", "hist_worst", "hist_years"]


def tc_tables(c: pd.DataFrame, trk: pd.DataFrame):
    """(storm, county) summary while the centre is within 500 km."""
    la, lo = c.lat.to_numpy(), c.lon.to_numpy()
    out = []
    for sid, g in trk.groupby("storm"):
        g = g.sort_values("t")
        if not ((g.lon < -60) & (g.lat > 18) & (g.wind >= TC_KT)).any():
            continue
        D = haversine_km(g.lat.to_numpy()[:, None], g.lon.to_numpy()[:, None], la[None], lo[None])
        hit = np.where(D.min(0) < 500)[0]
        if not len(hit):
            continue
        D = D[:, hit]
        w = g.wind.to_numpy()[:, None]
        local = w * np.minimum(1.0, 50.0 / np.maximum(D, 1)) ** 0.6     # simple radial wind decay
        near = (D <= TC_KM) & (w >= TC_KT)
        k = D.argmin(0); k2 = np.clip(k, 1, len(g) - 1)
        glat, glon = g.lat.to_numpy(), g.lon.to_numpy()
        vy = glat[k2] - glat[k2 - 1]; vx = (glon[k2] - glon[k2 - 1]) * np.cos(np.radians(glat[k2]))
        ry = la[hit] - glat[k2]; rx = (lo[hit] - glon[k2]) * np.cos(np.radians(glat[k2]))
        days = g.t.dt.normalize().to_numpy()
        for j, h in enumerate(hit):
            nd = days[near[:, j]]
            if not len(nd):
                continue
            out.append((sid, g.name.iloc[0], c.fips.iloc[h], nd.min(), nd.max(), local[:, j].max(), D[:, j].min(),
                        float(w[k[j], 0]), 111 * np.hypot(vx[j], vy[j]),
                        float(np.sign(vx[j] * ry[j] - vy[j] * rx[j]) < 0), int(near[:, j].sum())))
    return pd.DataFrame(out, columns=["storm", "tc_name", "fips", "d0", "d1", "tc_wind", "tc_dist", "tc_vmax",
                                      "tc_speed", "tc_right", "tc_hours"])


def neighbour_weights(c, km):
    D = haversine_km(c.lat.to_numpy()[:, None], c.lon.to_numpy()[:, None], c.lat.to_numpy()[None], c.lon.to_numpy()[None])
    W = ((D < km) & (D > 0)).astype("float32")
    return W / np.maximum(W.sum(1, keepdims=True), 1)


def load_claims() -> pd.DataFrame:
    import pyarrow.parquet as pq
    cols = ["countyCode", "dateOfLoss", "openDate", "amountPaidOnBuildingClaim", "amountPaidOnContentsClaim", "floodEvent"]
    d = pq.read_table(CACHE / "claims.parquet", columns=cols).to_pandas()
    d = d[d.countyCode.notna()]
    paid = lambda k: pd.to_numeric(d[k], errors="coerce").fillna(0).clip(lower=0)  # noqa: E731
    return pd.DataFrame({"fips": d.countyCode, "date": pd.to_datetime(d.dateOfLoss).astype("datetime64[ns]"),
                         "open": pd.to_datetime(d.openDate).astype("datetime64[ns]"),
                         "paid": (paid("amountPaidOnBuildingClaim") + paid("amountPaidOnContentsClaim")).astype(float),
                         "event": d.floodEvent})


def episodes(rain, tc, start, end):
    """Merge trigger days into episodes per county."""
    p3 = rain.rolling(3, min_periods=1).sum()
    trig = (p3.to_numpy() >= RAIN_TRIGGER_MM)
    col = {f: i for i, f in enumerate(rain.columns)}; day = {d: i for i, d in enumerate(rain.index)}
    last = len(rain) - 1
    for r in tc.itertuples():
        if r.fips in col and r.d0 in day:
            trig[day[r.d0]:min(last, day.get(r.d1, last)) + 1, col[r.fips]] = True
    i0, i1 = day[pd.Timestamp(start)], day[pd.Timestamp(end)]
    out = []
    for f, j in col.items():
        idx = np.where(trig[i0:i1 + 1, j])[0] + i0
        if not len(idx):
            continue
        cut = np.where(np.diff(idx) > GAP_DAYS + 1)[0]
        for a, b in zip(np.r_[idx[0], idx[cut + 1]], np.r_[idx[cut], idx[-1]]):
            out.append((f, j, a, b))
    return pd.DataFrame(out, columns=["fips", "j", "a", "b"]), p3


def water_matrices(index, fips):
    """Measured tide (m above MHHW), tide above the coast's 99th percentile, river flow ratio."""
    T = water.tide_matrix(index)
    return {"tide": T.reindex(columns=fips).to_numpy(),
            "tide_ex": (T - T.loc[:CLIM_END].quantile(0.99)).reindex(columns=fips).to_numpy(),
            "river": water.river_matrix(index).reindex(columns=fips).to_numpy()}


def surge_land(ep):
    """Share of the county's land lying below the peak tide level."""
    t = ep.tide.to_numpy(); z = np.zeros(len(ep))
    X = np.c_[z, ep.lt2, ep.lt4, ep.lt8]; lev = np.array([0.0, 2.0, 4.0, 8.0])
    k = np.clip(np.searchsorted(lev, np.nan_to_num(t), side="right") - 1, 0, 2); i = np.arange(len(ep))
    f = (np.clip(np.nan_to_num(t), 0, 8) - lev[k]) / (lev[k + 1] - lev[k])
    return np.where(np.isnan(t), np.nan, X[i, k] + f * (X[i, k + 1] - X[i, k]))


def assemble(rain, trk, start, end, wm=None, clim=None) -> pd.DataFrame:
    """Every feature for every county-episode in [start, end].

    The same function serves training, the before-landfall test and live use:
    `rain` (days x counties, mm) may end in forecast days and `trk` may be a
    forecast track. `wm` holds measured water; without it those columns are NaN.
    """
    c = counties(); c = c[c.fips.isin(rain.columns)].reset_index(drop=True)
    rain = rain[c.fips]; rain.index = rain.index.astype("datetime64[ns]")
    tc = tc_tables(c, trk)
    ep, p3 = episodes(rain, tc, start, end)
    if ep.empty:
        return ep
    R = rain.to_numpy(); P3 = p3.to_numpy(); P7 = rain.rolling(7, min_periods=1).sum().to_numpy()
    P14 = rain.rolling(14, min_periods=1).sum().to_numpy()
    cs = np.vstack([np.zeros((1, R.shape[1])), np.cumsum(np.nan_to_num(R.astype("float64")), 0)])
    N3 = P3 @ neighbour_weights(c, 75).T; N14 = P14 @ neighbour_weights(c, 150).T
    clim = climatology(rain).to_numpy() if clim is None else clim.reindex(c.fips).to_numpy()
    j, a, b = ep.j.to_numpy(), ep.a.to_numpy(), ep.b.to_numpy()
    s = np.maximum(a - 2, 0)      # a 3-day total that triggers on day a began on day a-2
    mx = lambda M: np.array([M[x:y + 1, k].max() for x, y, k in zip(a, b, j)])  # noqa: E731
    ep["start"], ep["end"] = rain.index[a], rain.index[b]
    ep["p1"] = np.array([R[x:y + 1, k].max() for x, y, k in zip(s, b, j)])
    ep["p3"], ep["p7"], ep["nb_p3"], ep["nb_p14"] = mx(P3), mx(P7), mx(N3), mx(N14)
    ep["ptot"] = cs[b + 1, j] - cs[s, j]; ep["days"] = b - a + 1
    ep["ante30"] = cs[s, j] - cs[np.maximum(s - 30, 0), j]; ep["ante90"] = cs[s, j] - cs[np.maximum(s - 90, 0), j]
    ep["p3_ratio"] = ep.p3 / np.maximum(clim[j], 10); ep["month"] = ep.start.dt.month
    n = len(rain); lo, tide_hi, riv_hi = np.maximum(a - 1, 0), np.minimum(b + 2, n), np.minimum(b + 4, n)

    def peak(M, hi):
        v = np.array([M[p:q, k][np.isfinite(M[p:q, k])].max(initial=-np.inf) for p, q, k in zip(lo, hi, j)])
        return np.where(np.isfinite(v), v, np.nan)
    for name, hi in (("tide", tide_hi), ("tide_ex", tide_hi), ("river", riv_hi)):
        ep[name] = peak(wm[name], hi) if wm else np.nan
    # strongest cyclone overlapping the episode
    m = ep[["fips", "a"]].reset_index().merge(tc, on="fips").merge(ep[["start", "end"]].reset_index(), on="index")
    m = m[(m.d0 <= m.end) & (m.d1 >= m.start)].sort_values("tc_wind").drop_duplicates("index", keep="last").set_index("index")
    for k in ["storm", "tc_name", "tc_wind", "tc_dist", "tc_vmax", "tc_speed", "tc_right", "tc_hours"]:
        ep[k] = m[k]
    ep[["tc_wind", "tc_vmax", "tc_speed", "tc_right", "tc_hours"]] = ep[["tc_wind", "tc_vmax", "tc_speed", "tc_right", "tc_hours"]].fillna(0)
    ep["tc_dist"] = ep.tc_dist.fillna(999)
    ep = ep.merge(c[["fips", "state", "water_share", "land_km2"]], on="fips").merge(geography.build(), on="fips")
    ep["surge_land"] = surge_land(ep)
    # exposure in force at the last quarter start before the episode
    x = county_exposure()
    # The policy file starts in 2009. Older storms use the 1 Jan 2010 count: an
    # approximation (training rows only; every test year has its true count).
    ep["asof"] = ep.start.clip(lower=pd.Timestamp("2010-01-01")).astype("datetime64[ns]")
    x = x[x.date >= "2010-01-01"].astype({"date": "datetime64[ns]"})
    ep = pd.merge_asof(ep.sort_values("asof"), x.sort_values("date"), left_on="asof", right_on="date", by="fips")
    ep = ep[ep.pol >= MIN_POLICIES].reset_index(drop=True)
    ep["log_pol"] = np.log(ep.pol); ep["pol_km2"] = ep.pol / ep.land_km2
    for a_, b_ in (("sfha", "n_sfha"), ("vzone", "n_v"), ("post", "n_post"), ("elevated", "n_elev")):
        ep[a_] = ep[b_] / ep.pol
    ep["mean_cov"] = (ep.bcov + ep.ccov) / ep.pol
    # history from earlier calendar years only
    yr = county_year_claims()
    cum = yr.cumsum(axis=1); worst = yr.cummax(axis=1)
    y = (ep.start.dt.year - 1).clip(upper=yr.columns.max()); at = lambda t: np.array([t.at[f, q] if f in t.index else 0 for f, q in zip(ep.fips, y)], float)  # noqa: E731
    ep["hist_years"] = y - 1977
    ep["hist_rate"] = at(cum) / ep.hist_years / ep.pol; ep["hist_worst"] = at(worst) / ep.pol
    ep["year"] = ep.start.dt.year
    # storms that hit together must stay together in cross-validation
    ep["group"] = ep.storm.where(ep.storm.notna(), "W" + ep.start.dt.strftime("%G%V"))
    return ep.drop(columns=["j", "a", "b", "date", "asof"]).sort_values(["fips", "start"]).reset_index(drop=True)


def county_exposure() -> pd.DataFrame:
    """Policies in force by county and quarter. On the server: the latest quarter only."""
    live = LIVE / "county_exposure.csv.gz"
    if not (CACHE / "exposure.parquet").exists() and live.exists():
        x = pd.read_csv(live, dtype={"fips": str})
        return x.assign(date=np.datetime64("2010-01-01", "ns"))      # one snapshot, valid for any live date
    e = exposure.build()
    w = lambda k, q: e[q].groupby([e.fips[q], e.date[q]])[k].sum()  # noqa: E731
    al = e.n > 0
    e["date"] = e.date.astype("datetime64[ns]")
    return pd.DataFrame({"pol": w("n", al), "bcov": w("bcov", al), "ccov": w("ccov", al), "n_sfha": w("n", e.zone != "X"),
                         "n_v": w("n", e.zone == "V"), "n_post": w("n", e.post == 1), "n_elev": w("n", e.elev == 1)}).fillna(0).reset_index()


def climatology(rain) -> pd.Series:
    """99.5th percentile of 3-day rain per county, 1996-2018 only."""
    return rain.rolling(3, min_periods=1).sum().loc[:CLIM_END].quantile(0.995)


def county_year_claims() -> pd.DataFrame:
    p, live = CACHE / "county_year_claims.parquet", LIVE / "county_year_claims.csv.gz"
    if not (CACHE / "claims.parquet").exists() and live.exists():
        t = pd.read_csv(live, dtype={"fips": str}).set_index("fips"); t.columns = t.columns.astype(int)
        return t
    if not p.exists():
        cl = load_claims()
        t = cl.groupby([cl.fips, cl.date.dt.year]).size().unstack(fill_value=0).reindex(columns=range(1978, 2026), fill_value=0)
        t.columns = t.columns.astype(str); t.to_parquet(p)
    t = pd.read_parquet(p); t.columns = t.columns.astype(int)
    return t


def build(start="1997-01-01", end="2025-12-31", force=False) -> pd.DataFrame:
    path = CACHE / "episodes.parquet"
    if path.exists() and not force:
        return pd.read_parquet(path)
    rain = rain_matrix(); rain.index = rain.index.astype("datetime64[ns]")
    fips = [f for f in counties().fips if f in rain.columns]
    ep = assemble(rain[fips], tracks(), start, end, water_matrices(rain.index, fips))
    ep["eid"] = ep.index
    # outcome: claims with a loss date in the window; overlaps go to the later episode
    cl = load_claims()
    r = cl[cl.date >= "1996-12-01"].sort_values("date")
    r = pd.merge_asof(r, ep[["fips", "start", "end", "eid"]].assign(w0=ep.start - pd.Timedelta(days=CLAIM_PRE + 2)).sort_values("w0"),
                      left_on="date", right_on="w0", by="fips")
    r = r[r.eid.notna() & (r.date <= r.end + pd.Timedelta(days=CLAIM_POST))]
    r["lag"] = (r.open - r.end).dt.days
    g = r.groupby("eid")
    ep["claims"] = ep.eid.map(g.size()).fillna(0); ep["paid"] = ep.eid.map(g.paid.sum()).fillna(0.0)
    ep["n_paid"] = ep.eid.map(r[r.paid > 0].groupby("eid").size()).fillna(0)
    for k in (3, 7, 14):          # claims already opened k days after the episode ended
        ep[f"open{k}"] = ep.eid.map(r[r.lag <= k].groupby("eid").size()).fillna(0)
    ep.to_parquet(path)
    r[["eid", "fips", "date", "open", "lag", "paid", "event"]].to_parquet(CACHE / "episode_claims.parquet")
    return ep


if __name__ == "__main__":
    d = build(force=True)
    t = d[d.year <= 2018]         # never print test-year outcomes
    print("rows", len(d), "| train rows", len(t), "| train claims", int(t.claims.sum()), "| zero-claim share", round((t.claims == 0).mean(), 3))
    cl = load_claims(); n = ((cl.date >= "1997-01-01") & (cl.date < "2019-01-01")).sum()
    print("share of all 1997-2018 claims captured by episodes", round(t.claims.sum() / n, 3))
    print(t.groupby("tc_name").claims.sum().sort_values().tail(16).to_string())
