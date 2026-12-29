#!/usr/bin/env python3
"""Tests S and N of docs/PREREG_SURGE.md.   surge_check.py [S|N] [--dev]

  --dev   harness check on development years only: S on 2015-2018 (trained to 2014),
          N on 2018 (trained to 2017). Nothing is written."""
import json
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); warnings.filterwarnings("ignore")
from pipeline.forecast import dataset as D, lead, live, model as M, sources as S, surge as G  # noqa: E402
from validation.forecast_check import county_history, lookup_table, summary  # noqa: E402

DEV = "--dev" in sys.argv
W, WS = M.WEATHER_FEATURES, M.WEATHER_FEATURES + G.FEATURES
OUT = M.OUT / "surge_check.json"


def rms(a, p):
    return round(float(np.sqrt(np.mean(M.logerr(a, p) ** 2))), 3)


def table(trk):
    p = S.CACHE / "surge" / "county_surge_track.parquet"
    if not p.exists():
        G.county_surge(trk).to_parquet(p)
    return pd.read_parquet(p)


def fitted(tr, feats):
    """Model and its median correction, from storms held out within training."""
    from sklearn.model_selection import GroupKFold
    n = np.zeros(len(tr))
    for a, b in GroupKFold(6).split(tr, groups=tr.group):
        n[b] = M.fit_counts(tr.iloc[a], feats).predict(tr.iloc[b][feats]) * tr.pol.to_numpy(float)[b]
    g = M.scored(M.storm_table(tr, n, n)); r = M.logerr(g.claims, g.pred)
    return M.fit_counts(tr, feats), float(np.median(r)), {q: float(np.quantile(r, q)) for q in (.1, .5, .9)}


def best_tracks(year):
    """This season's storms from NHC working tracks, hourly."""
    out = []
    for n in range(1, 31):
        s = f"AL{n:02d}{year}"; d = live.track_so_far(s, pd.Timestamp(f"{year}-12-31"))
        if d is not None and len(d) > 1:
            out.append(d.set_index("t").sort_index().resample("1h").interpolate("time").reset_index().assign(storm=s, name=s))
    return pd.concat(out, ignore_index=True)


def outcomes(ep, last):
    """Same claim-matching rule as dataset.build."""
    cl = D.load_claims(); ep = ep.assign(eid=np.arange(len(ep)))
    r = cl[(cl.date >= ep.start.min() - pd.Timedelta(days=5)) & (cl.date <= last)].sort_values("date")
    q = ep[["fips", "end", "eid"]].assign(w0=(ep.start - pd.Timedelta(days=D.CLAIM_PRE + 2)).astype("datetime64[ns]"))
    r = pd.merge_asof(r, q.sort_values("w0"), left_on="date", right_on="w0", by="fips")
    r = r[r.eid.notna() & (r.date <= r.end + pd.Timedelta(days=D.CLAIM_POST))]
    return ep.assign(claims=ep.eid.map(r.groupby("eid").size()).fillna(0), paid=0.0)


def lead_rows(ids, contact, trk, rain, clim, models, actual, names):
    issue = {i: pd.Timestamp(contact[i]) - pd.Timedelta(days=1) for i in ids}
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(lambda i: (lead.gfs_rain(issue[i]), lead.nhc_forecast(i, issue[i])), ids))
    out = []
    for i in ids:
        ep = lead.forecast_rows(i, issue[i], rain, clim)
        r = {"storm": names[i], "id": i, "issued": f"{issue[i]:%Y-%m-%d}", "actual": int(actual[i]), "shipped": None, "surge": None, "pol": 0.0, "surge_input": None}
        if ep is not None and len(ep):
            f = lead.nhc_forecast(i, issue[i]); g = pd.concat([trk[(trk.storm == i) & (trk.t < f.t.min())], f])
            sg, src = G.forecast_features(i, issue[i], g); e2 = G.attach(ep, sg); pol = ep.pol.to_numpy(float)
            (m, k, _), (ms, ks, _) = models
            r.update(shipped=round(float((m.predict(ep[W]) * pol).sum() * np.exp(k))), surge=round(float((ms.predict(e2[WS]) * e2.pol.to_numpy(float)).sum() * np.exp(ks))), pol=float(pol.sum()), surge_input=src)
        out.append(r)
    return pd.DataFrame(out)


def compare(r):
    q = r[r.shipped.notna() & (r["pol"] >= M.MIN_STORM_POLICIES) & (r.shipped >= 100)].astype({"shipped": float, "surge": float})
    return q, {k: {**summary(q.actual, q[k]), "rms_log": rms(q.actual, q[k])} for k in ("shipped", "surge")} if len(q) > 2 else None


def test_s():
    cut, last = (2014, 2018) if DEV else (2018, 2025)
    trk = S.tracks(); d = G.attach(pd.read_parquet(S.CACHE / "episodes.parquet"), table(trk))
    tr, te = d[d.year <= cut].reset_index(drop=True), d[(d.year > cut) & (d.year <= last)].reset_index(drop=True)
    models = [fitted(tr, W), fitted(tr, WS)]
    rain = S.rain_matrix(); rain.index = rain.index.astype("datetime64[ns]"); clim = D.climatology(rain)
    t = te[te.storm.notna() & (te.start >= "2015-07-15")].groupby("storm").agg(name=("tc_name", "first"), claims=("claims", "sum"))
    con = D.tc_tables(S.counties(), trk[trk.storm.isin(t.index)]).groupby("storm").d0.min()
    r = lead_rows(list(t.index), con, trk, rain, clim, models, t.claims, t.name); q, cmp_ = compare(r)
    pw = {}
    ref = M.scored(M.storm_table(te, *[models[0][0].predict(te[W]) * te.pol.to_numpy(float)] * 2)); ref = ref[ref.name.notna()].index
    for nm, (m, k, _), f in (("shipped", models[0], W), ("surge", models[1], WS)):
        p = m.predict(te[f]) * te.pol.to_numpy(float) * np.exp(k); g = M.storm_table(te, p, p).loc[ref]; pw[nm] = {**summary(g.claims, g.pred), "rms_log": rms(g.claims, g.pred)}
    a, b = cmp_["shipped"], cmp_["surge"]
    return {"train": [1997, cut], "test": [cut + 1, last], "before_landfall": cmp_, "perfect_weather_tropical": pw, "storms": r.to_dict("records"),
            "decision": {"S1_rms_5pct_lower": b["rms_log"] <= .95 * a["rms_log"], "S2_within_3x_not_lower": b["within_3x"] >= a["within_3x"],
                         "S3_perfect_weather_not_worse": pw["surge"]["typical_factor"] <= 1.02 * pw["shipped"]["typical_factor"]}}


def test_n():
    d = pd.read_parquet(S.CACHE / "episodes.parquet"); old = S.tracks()
    year, end = (2018, "2018-10-15") if DEV else (2026, "2026-10-15")
    d = G.attach(d[d.year < year].reset_index(drop=True), table(old))
    trk = best_tracks(year)
    rain = S.rain_matrix("202611"); rain.index = rain.index.astype("datetime64[ns]"); rain = rain[[f for f in S.counties().fips if f in rain.columns]]
    clim = D.climatology(S.rain_matrix().pipe(lambda x: x.set_axis(x.index.astype("datetime64[ns]"))))
    ep = D.assemble(rain.loc[:f"{year}-11-15"].dropna(how="all"), trk, f"{year}-01-01", end, None, clim); ep = G.attach(ep, G.county_surge(trk))
    ep = outcomes(ep, pd.Timestamp(end) + pd.Timedelta(days=30))
    if DEV:
        ship = fitted(d, W)
    else:                               # the committed model file, not a refit
        c, _, meta = M.load("weather"); ship = (c, meta["calibration"]["log_mean"], {float(k): v for k, v in meta["calibration"]["claims_q"].items()})
    sur = fitted(d, WS); pol = ep.pol.to_numpy(float)
    p = ship[0].predict(ep[W]) * pol; g = M.scored(M.storm_table(ep, p, p)); q = ship[2]
    P = {"shipped": p * np.exp(ship[1]), "surge": sur[0].predict(ep[WS]) * pol * np.exp(sur[1]), "lookup_table": lookup_table(d, ep), "county_history": county_history(d, ep)}
    st = {k: M.storm_table(ep, v, v).loc[g.index].pred for k, v in P.items()}
    res = {k: {**summary(g.claims, v), "rms_log": rms(g.claims, v)} for k, v in st.items()}
    cov = float(((g.claims >= g.pred * np.exp(q[.1]) - 1) & (g.claims <= g.pred * np.exp(q[.9]) + 1)).mean())
    t = ep[ep.storm.notna()].groupby("storm").claims.sum(); con = D.tc_tables(S.counties(), trk).groupby("storm").d0.min()
    r = lead_rows(list(t.index), con, trk, rain, clim, [ship, sur], t, dict(zip(t.index, t.index)))
    top = np.argsort(-p)[:int(.02 * len(p))]
    a = res["shipped"]
    return {"period": [f"{year}-01-01", end], "rows": len(ep), "claims_in_rows": int(ep.claims.sum()), "claims_in_scored_storms": int(g.claims.sum()), "storms": res, "range_80_coverage": round(cov, 3),
            "claims_in_top_2pct_of_rows": round(float(ep.claims.to_numpy()[top].sum() / ep.claims.sum()), 3), "total_forecast_over_actual": round(float(P["shipped"].sum() / ep.claims.sum()), 2),
            "largest": [{"group": i, "actual": int(x.claims), **{k: round(float(st[k][i])) for k in P}} for i, x in g.sort_values("claims", ascending=False).head(12).iterrows()],
            "named_storms_before_landfall": r.to_dict("records"), "before_landfall_scored": compare(r)[1] if len(compare(r)[0]) >= 5 else None,
            "decision": {"N1_beats_both_baselines": a["typical_factor"] < min(res[k]["typical_factor"] for k in ("lookup_table", "county_history")), "N2_55pct_within_2x": a["within_2x"] >= .55, "N3_range_70_to_90pct": .70 <= cov <= .90}}


if __name__ == "__main__":
    for k in [x for x in sys.argv[1:] if x in ("S", "N")] or ["S", "N"]:
        r = json.loads(json.dumps({"S": test_s, "N": test_n}[k](), default=lambda v: v.item() if hasattr(v, "item") else str(v))); print(k, json.dumps(r, indent=1))
        if not DEV:
            o = json.loads(OUT.read_text()) if OUT.exists() else {}; assert k not in o, "already scored"; o[k] = r; OUT.write_text(json.dumps(o, indent=1))
