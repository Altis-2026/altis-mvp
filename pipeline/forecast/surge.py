"""Storm surge at 10,000 coastal census tracts from a cyclone track (observed or forecast).

Physics, one storm hour at a time:
  wind   rotating vortex with 20 degrees inflow and half the forward motion; size from
         the reported 34-kt radius when there is one
  setup  Cd * rho_air/rho_water / g * U^2 * K, where K is the integral of dx / depth
         along the sea floor in the direction the wind comes from (shallow, wide
         shelves pile up more water), from ETOPO1 bathymetry
  plus the inverse barometer
The raw height is calibrated to NOAA tide gauges on 1996-2018 storms.
What floods uses (a) built-up land below the water height (3DEP 10 m) and
(b) the Hurricane Center's own SLOSH maximum flood maps for the category of
storm that this tract effectively feels. Shares are weighted by insured policies.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np
import pandas as pd

from .sources import CACHE, LIVE

D = CACHE / "surge"
TABLE = LIVE / "surge_tracts.csv.gz"
NDIR, STEP_KM, REACH_KM = 16, 2.0, 160.0
CD, AIR_WATER, G = 2.0e-3, 1.2e-3, 9.81
KT = 0.514444
SAFFIR = np.array([17.5, 33.0, 43.0, 50.0, 58.0, 70.0])      # m/s: none, category 1..5
ELEV_M = np.array([0, .5, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8])
FEATURES = ["sg_max", "sg_eta", "sg_flood", "sg_deep", "sg_wet", "sg_dep", "sg_levee"]
PSURGE_OFFSET_M = 0.45
FLOOR_M = 0.6                      # water this deep outside usually reaches living space


def shelf_factor(lat, lon):
    """K for 16 wind-from directions at each point: integral of dx / (depth + 2 m) over water."""
    Z = np.load(D / "etopo.npy")
    ny, nx = Z.shape
    def at(la, lo):
        i = np.clip(((47 - la) * 60).astype(int), 0, ny - 1); j = np.clip(((lo + 100) * 60).astype(int), 0, nx - 1)
        return -Z[i, j]
    K = np.zeros((len(lat), NDIR)); s = np.arange(STEP_KM / 2, REACH_KM, STEP_KM)
    for k in range(NDIR):
        b = 2 * np.pi * k / NDIR
        la = lat[:, None] + s[None] * np.cos(b) / 111; lo = lon[:, None] + s[None] * np.sin(b) / (111 * np.cos(np.radians(lat[:, None])))
        h = at(la, lo); water = h > 0.5
        # land beyond the first water blocks the fetch once it is more than 15 km wide
        seen = np.cumsum(water, 1) > 0; run = np.zeros_like(h)
        c = np.zeros(len(lat))
        for q in range(len(s)):
            c = np.where(water[:, q], 0, c + STEP_KM); run[:, q] = c
        blocked = np.cumsum((run > 15) & seen, 1) > 0
        first = np.where(seen.any(1), np.argmax(seen, 1) * STEP_KM, 999)
        ok = water & ~blocked & (first[:, None] <= 40)
        K[:, k] = (np.where(ok, 1000 * STEP_KM / (np.clip(h, 0, None) + 2), 0)).sum(1)
    return K


def vortex(g, lat, lon):
    """Wind (m/s, direction it blows FROM in radians) and pressure deficit, hours x points."""
    la, lo = g.lat.to_numpy()[:, None], g.lon.to_numpy()[:, None]
    vm = g.wind.to_numpy()[:, None] * KT; r34 = g.r34.to_numpy()[:, None] * 1.852
    x = (lon[None] - lo) * 111 * np.cos(np.radians(la)); y = (lat[None] - la) * 111
    r = np.hypot(x, y) + 1
    rm = np.clip(46.4 * np.exp(-0.0155 * vm + 0.0169 * la), 12, 120)
    with np.errstate(divide="ignore", invalid="ignore"):
        e = np.log(np.maximum(vm, 17.6) / 17.5) / np.log(np.maximum(r34, 1) / rm)
    e = np.where((r34 > rm * 1.2) & (vm > 18), np.clip(e, 0.2, 0.9), 0.5)
    v = vm * np.where(r < rm, r / rm, (rm / r) ** e)
    v = v * np.clip((900 - r) / 300, 0, 1)
    th = np.arctan2(y, x) + np.pi / 2 + np.radians(20)                       # counter-clockwise, turned inward
    t = g.t.astype("int64").to_numpy() / 3.6e12 if str(g.t.dtype) == "datetime64[ns]" else g.t.astype("datetime64[ns]").astype("int64").to_numpy() / 3.6e12
    dt = np.maximum(np.gradient(t), 1e-6) if len(t) > 1 else np.ones(1)
    tx = np.gradient(g.lon.to_numpy()) * 111000 * np.cos(np.radians(g.lat.to_numpy())) / dt / 3600 if len(t) > 1 else np.zeros(1)
    ty = np.gradient(g.lat.to_numpy()) * 111000 / dt / 3600 if len(t) > 1 else np.zeros(1)
    f = np.where(vm > 0, v / np.maximum(vm, 1), 0) * 0.5
    u, w = v * np.cos(th) + f * tx[:, None], v * np.sin(th) + f * ty[:, None]
    dp = (np.maximum(vm / KT, 1) / 6.3) ** 2 * 1.0 * (1 - np.exp(-(rm / r)))  # hPa
    return np.hypot(u, w), np.arctan2(-u, -w) % (2 * np.pi), np.minimum(dp, 130)


def raw_surge(g, lat, lon, K):
    """Peak water rise (m, uncalibrated) and the peak effective wind (m/s) that drives it."""
    U, frm, dp = vortex(g, lat, lon)
    k = frm / (2 * np.pi) * NDIR; i = np.floor(k).astype(int) % NDIR; a = k - np.floor(k); p = np.arange(len(lat))[None]
    kk = K[p, i] * (1 - a) + K[p, (i + 1) % NDIR] * a
    s = CD * AIR_WATER / G * U ** 2 * kk
    n = len(s)
    if n >= 3:                                                                # water needs hours to respond
        s = (s + np.vstack([s[:1], s[:-1]]) + np.vstack([s[:1], s[:1], s[:-2]])) / 3
    eta = s + 0.0100 * dp
    eff = U * np.sqrt(kk / np.maximum(K.max(1), 1)[None])
    return eta.max(0), eff.max(0)


@lru_cache(maxsize=1)
def tracts() -> tuple[pd.DataFrame, np.ndarray]:
    t = pd.read_csv(TABLE, dtype={"tract": str, "fips": str})
    return t, t[[f"k{i}" for i in range(NDIR)]].to_numpy(float)


def calibrated(raw):
    """Metres above mean higher high water, from the gauge fit stored with the table."""
    import json
    c = json.loads((LIVE / "surge_fit.json").read_text())
    return np.maximum(0, c["a"] + c["b"] * np.maximum(raw, 0) ** c["p"])


def near(trk):
    """Hours in which the storm can push water at the US Atlantic or Gulf coast."""
    return trk[(trk.wind >= 25) & trk.lat.between(18, 47) & trk.lon.between(-100, -60)]


def _share_below(t, h):
    """Share of each tract's built-up land lower than h (m above NAVD88)."""
    E = np.c_[np.zeros(len(t)), t[[f"e{int(2 * k)}" for k in ELEV_M[1:]]].to_numpy()]
    q = np.clip(np.searchsorted(ELEV_M, h, side="right") - 1, 0, len(ELEV_M) - 2); i = np.arange(len(t))
    f = np.clip((h - ELEV_M[q]) / (ELEV_M[q + 1] - ELEV_M[q]), 0, 1)
    return E[i, q] * (1 - f) + E[i, q + 1] * f


def track_surge(g):
    """Physics only: water above mean higher high water (m) and effective wind at every tract."""
    t, K = tracts(); g = near(g).sort_values("t")
    if len(g) < 2:
        return np.zeros(len(t)), np.zeros(len(t))
    raw, eff = raw_surge(g, t.lat.to_numpy(), t.lon.to_numpy(), K)
    return calibrated(raw), eff


def gauge_corrected(eta, g_lat, g_lon, g_obs, g_eta, km=60.0, lam=0.05):
    """Pull the surge map toward measured peaks; the pull fades over about 60 km.
    Settings chosen by hiding each gauge in turn on 1996-2018 storms."""
    from .sources import haversine_km
    t, _ = tracts()
    if not len(g_lat):
        return eta
    d = haversine_km(t.lat.to_numpy()[:, None], t.lon.to_numpy()[:, None], np.asarray(g_lat)[None], np.asarray(g_lon)[None])
    w = np.exp(-d / km)
    return np.maximum(0, eta + (w @ (np.asarray(g_obs) - np.asarray(g_eta))) / (w.sum(1) + lam))


def county_features(eta, eff) -> pd.DataFrame:
    """County surge features from tract water heights (m above MHHW) and effective wind.

    sg_flood is the share of the county's insured policies on built land that the
    surge newly covers and sg_deep the share under at least 0.6 m of it. On past storms
    shallow surge rarely led to claims and deep surge nearly always did. Land behind
    levees is kept apart in sg_levee."""
    t, _ = tracts(); i = np.arange(len(t)); dry = 1 - t.lev.to_numpy()
    flood = np.maximum(0, _share_below(t, t.base.to_numpy() + eta) - _share_below(t, t.base.to_numpy() + 0.3)) * dry
    deep = np.maximum(0, _share_below(t, t.base.to_numpy() + eta - FLOOR_M) - _share_below(t, t.base.to_numpy() + 0.3)) * dry
    c = np.interp(eff, SAFFIR, np.arange(6.0)); q = np.minimum(c.astype(int), 4); f = c - q
    W = np.c_[np.zeros(len(t)), t[[f"wet{k}" for k in range(1, 6)]].to_numpy()]; P = np.c_[np.zeros(len(t)), t[[f"dep{k}" for k in range(1, 6)]].to_numpy()]
    w = t.w.to_numpy()
    x = pd.DataFrame({"fips": t.fips.to_numpy(), "sg_max": eta, "ew": eta * w, "w": w, "sg_flood": flood * w, "sg_deep": deep * w,
                      "sg_wet": (W[i, q] * (1 - f) + W[i, q + 1] * f) * w, "sg_dep": (P[i, q] * (1 - f) + P[i, q + 1] * f) * w,
                      "sg_levee": t.lev.to_numpy() * eta * w})
    r = x.groupby("fips").agg({"sg_max": "max", **{k: "sum" for k in ("ew", "w", "sg_flood", "sg_deep", "sg_wet", "sg_dep", "sg_levee")}})
    r["sg_eta"] = r.ew / r.w.clip(lower=1e-6)
    return r[FEATURES].reset_index()


def storm_features(g) -> pd.DataFrame | None:
    """County surge features for one storm track; None when it never reaches the coast."""
    g = near(g)
    if len(g) < 6:
        return None
    eta, eff = track_surge(g)
    return county_features(eta, eff) if (eta > 0.25).any() else None


def county_surge(trk, workers=4) -> pd.DataFrame:
    """Physics surge features for every storm in a track table."""
    from concurrent.futures import ProcessPoolExecutor
    ids, gs = zip(*trk.groupby("storm"))
    with ProcessPoolExecutor(workers) as ex:
        r = [x.assign(storm=i) for i, x in zip(ids, ex.map(storm_features, gs, chunksize=4)) if x is not None]
    return pd.concat(r, ignore_index=True)


def forecast_features(storm, issue, trk) -> tuple[pd.DataFrame | None, str]:
    """Before landfall: the Hurricane Center's own surge forecast when one is out, else our physics.

    Uses the height with a 10% chance of being exceeded. On 2012-2018 storms the archived
    heights sat about 0.45 m below the gauges, so that offset is added back."""
    from . import psurge
    f = storm_features(trk)
    if f is None:
        return None, "none"
    t, _ = tracts()
    for h in (0, 6, 12):
        try:
            p = psurge.heights(storm, issue - pd.Timedelta(hours=h), t.lat.to_numpy(), t.lon.to_numpy(), levels=(10,))
        except Exception:                       # the archive being down must not stop the forecast
            p = None
        if p is not None:
            eta = np.where(np.isnan(p[:, 0]), 0, np.maximum(0, p[:, 0] + PSURGE_OFFSET_M - t.base.to_numpy()))
            return county_features(eta, track_surge(trk)[1]), "nhc"
    return f, "physics"


def attach(ep, sg) -> pd.DataFrame:
    """Add surge features to county-episode rows; zero away from the coast or without a cyclone."""
    if sg is None or not len(sg):
        return ep.assign(**{k: 0.0 for k in FEATURES})
    return ep.merge(sg, on=["storm", "fips"] if "storm" in sg else ["fips"], how="left").fillna({k: 0.0 for k in FEATURES})


def build_table():
    """Static tract table from the downloads in forecast_cache/surge (see docs/PREREG_SURGE.md)."""
    import gzip

    import shapefile
    m = pd.read_csv(D / "tract_mom.csv", dtype={"tract": str}).set_index("tract"); e = pd.read_csv(D / "tract_elev.csv", dtype={"GEOID": str}).set_index("GEOID")
    r = shapefile.Reader(str(D / "tract" / "cb_2020_us_tract_500k.shp"), encoding="utf8", encodingErrors="replace")
    allt, xy = {}, {}
    for s in r.iterShapeRecords():
        i = s.record["GEOID"]; allt[i] = 1
        if i in e.index:
            p = np.array(s.shape.points); b = p.mean(0); xy[i] = (b[1], b[0])
    w = pd.read_csv(D / "tract_terms.csv", dtype={"tract": str}).set_index("tract").terms
    hit = w.index.isin(list(allt)); base = pd.Series(list(allt)).groupby(pd.Series(list(allt)).str[:9]).agg(list)
    add = [(i, n / len(base[k[:9]])) for k, n in w[~hit].items() if k[:9] in base.index for i in base[k[:9]]]
    w = pd.concat([w[hit], pd.DataFrame(add, columns=["tract", "n"]).groupby("tract").n.sum()]).groupby(level=0).sum()
    share = w / w.groupby(w.index.str[:5]).transform("sum")
    for c in (5,):                       # category 5 is not modelled in the north: use category 4
        no = m[f"wet{c}"] < m[f"wet{c - 1}"]
        for k in ("wet", "dep"):
            m.loc[no, f"{k}{c}"] = m.loc[no, f"{k}{c - 1}"]
    t = pd.DataFrame(index=[i for i in e.index if i in xy]); t["fips"] = t.index.str[:5]
    t["lat"], t["lon"] = zip(*[xy[i] for i in t.index]); t["w"] = share.reindex(t.index).fillna(0)
    for h in ELEV_M[1:]:
        t[f"e{int(2 * h)}"] = e[f"e{int(2 * h)}"].reindex(t.index).fillna(0)
    t = t.join(m[[f"{k}{c}" for k in ("wet", "dep") for c in range(1, 6)]]); t["lev"] = m.lev1.reindex(t.index)
    # local height of normal high tide above NAVD88, from the nearest tide gauges
    from .sources import haversine_km
    q = pd.read_csv(CACHE / "tide_stations.csv", dtype={"id": str}).merge(pd.read_csv(D / "datum.csv", dtype={"id": str}), on="id").dropna()
    W = np.exp(-haversine_km(t.lat.to_numpy()[:, None], t.lon.to_numpy()[:, None], q.lat.to_numpy()[None], q.lon.to_numpy()[None]) / 25)
    t["base"] = W @ q.mhhw_navd.to_numpy() / W.sum(1)
    K = shelf_factor(t.lat.to_numpy(), t.lon.to_numpy())
    for i in range(NDIR):
        t[f"k{i}"] = K[:, i].round(0)
    t = t[(K.max(1) > 0) & (t.w > 0)].round(4); t.index.name = "tract"
    TABLE.write_bytes(gzip.compress(t.to_csv().encode(), mtime=0))
    print(len(t), "tracts; policies weighted:", round(float(w.reindex(t.index).sum() / w.sum()), 3))
