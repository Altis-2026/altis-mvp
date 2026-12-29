#!/usr/bin/env python3
"""Storm claims forecast: one locked test on 2019-2025. Protocol: docs/PREREG_FORECAST.md (part A).

  --dev   train to 2014, score 2015-2018 (harness check; nothing written)"""
import json
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); warnings.filterwarnings("ignore")
from pipeline.forecast import dataset as D, lead, model as M, sources as S  # noqa: E402

DEV = "--dev" in sys.argv
CUT, LAST = (2014, 2018) if DEV else (2018, 2025)
L = np.log


def lookup_table(tr, te):
    """What a careful analyst would do: claim rate by rain band x wind band."""
    k = lambda x: np.digitize(x.p3, [50, 75, 100, 150, 200, 300, 450]) * 10 + np.digitize(x.tc_wind, [20, 34, 50, 64, 83])  # noqa: E731
    g = tr.groupby(k(tr))[["claims", "pol"]].sum()
    return pd.Series(k(te)).map(g.claims / g.pol).fillna(tr.claims.sum() / tr.pol.sum()).to_numpy() * te.pol.to_numpy()


def county_history(tr, te):
    """Each county's own past claims per policy per episode, shrunk to the national rate."""
    r = tr.claims.sum() / tr.pol.sum(); g = tr.groupby("fips")[["claims", "pol"]].sum()
    return te.fips.map((g.claims + r * 20000) / (g.pol + 20000)).fillna(r).to_numpy() * te.pol.to_numpy()


def summary(act, pred):
    e = np.abs(M.logerr(act, pred))
    return {"n": len(e), "typical_factor": round(float(np.exp(np.median(e))), 3), "within_1.25x": round(float((e < L(1.25)).mean()), 3),
            "within_1.5x": round(float((e < L(1.5)).mean()), 3), "within_2x": round(float((e < L(2)).mean()), 3),
            "within_3x": round(float((e < L(3)).mean()), 3), "rank": round(float(pd.Series(np.asarray(act)).corr(pd.Series(np.asarray(pred)), method="spearman")), 3)}


def main():
    d = pd.read_parquet(S.CACHE / "episodes.parquet")
    tr, te = d[d.year <= CUT].reset_index(drop=True), d[(d.year > CUT) & (d.year <= LAST)].reset_index(drop=True)
    F, W = D.FEATURES, M.WEATHER_FEATURES
    n, usd = M.oof(tr, F); cal = M.calibrate(M.scored(M.storm_table(tr, n, usd)))          # ranges from training storms only
    nw, uw = M.oof(tr, W); calw = M.calibrate(M.scored(M.storm_table(tr, nw, uw)))
    c, s = M.fit_counts(tr, F), M.fit_severity(tr, F); p, u = M.predict(te, c, s, F)
    g = M.scored(M.storm_table(te, p, u)); best = g.pred * np.exp(cal["log_mean"])
    res = {"train": [1997, CUT], "test": [CUT + 1, LAST], "test_rows": len(te), "test_claims": int(te.claims.sum()), "storms_scored": len(g),
           "share_of_test_claims_in_scored_storms": round(float(g.claims.sum() / te.claims.sum()), 3)}
    base = {"lookup_table": lookup_table(tr, te), "county_history": county_history(tr, te)}
    st = {k: M.storm_table(te, v, v).loc[g.index].pred for k, v in base.items()}
    res["after_storm"] = {"model": summary(g.claims, best), **{k: summary(g.claims, v) for k, v in st.items()}}
    tc = g.name.notna(); res["after_storm"]["model_tropical_only"] = summary(g.claims[tc], best[tc])
    top = lambda q: round(float(te.claims.to_numpy()[np.argsort(-q)[:int(.02 * len(q))]].sum() / te.claims.sum()), 3)  # noqa: E731
    res["claims_in_top_2pct_of_rows"] = {"model": top(p), **{k: top(v) for k, v in base.items()}}
    q = cal["claims_q"]; res["range_80_coverage"] = round(float(((g.claims >= g.pred * np.exp(q[.1]) - 1) & (g.claims <= g.pred * np.exp(q[.9]) + 1)).mean()), 3)
    q = cal["usd_q"]; res["usd_range_80_coverage"] = round(float(((g.paid >= g.pred_usd * np.exp(q[.1])) & (g.paid <= g.pred_usd * np.exp(q[.9]))).mean()), 3)
    e = np.abs(M.logerr(g.paid, g.pred_usd * np.exp(q[.5]), 1e5)); res["usd"] = {"typical_factor": round(float(np.exp(np.median(e))), 2), "within_2x": round(float((e < L(2)).mean()), 3), "within_3x": round(float((e < L(3)).mean()), 3)}
    # early claims: whole market, then a carrier holding a random 1% or 5% of policies
    res["with_early_claims"], res["small_book"] = {}, {}; rng = np.random.default_rng(0)
    for k in (3, 7, 14):
        b, lo, hi = M.update(g.pred, g[f"open{k}"], k, cal); only = g[f"open{k}"] / np.exp(cal["reporting"][k]["log_share"])
        res["with_early_claims"][k] = {"combined": summary(g.claims, b), "claims_only": summary(g.claims, only),
                                       "range_80_coverage": round(float(((g.claims >= lo) & (g.claims <= hi)).mean()), 3)}
        for share in (.01, .05):
            err = {"combined": [], "claims_only": [], "forecast_only": []}
            for _ in range(10):
                o = rng.binomial(g[f"open{k}"].astype(int), share); a = o + rng.binomial((g.claims - g[f"open{k}"]).clip(lower=0).astype(int), share)
                for nm, v in (("combined", M.update(g.pred * share, o, k, cal)[0]), ("claims_only", o / np.exp(cal["reporting"][k]["log_share"])), ("forecast_only", best * share)):
                    err[nm].append(np.abs(np.log((a + 1) / (v + 1))).mean())
            res["small_book"][f"{share:.0%} book, day {k}"] = {nm: round(float(np.exp(np.mean(v))), 3) for nm, v in err.items()}
    # before landfall, with the forecasts issued at the time
    rain = S.rain_matrix(); rain.index = rain.index.astype("datetime64[ns]"); clim = D.climatology(rain)
    t = te[te.storm.notna() & (te.start >= "2015-07-15")].groupby("storm").agg(name=("tc_name", "first"), claims=("claims", "sum"))
    trk = S.tracks(); co = S.counties(); contact = D.tc_tables(co, trk[trk.storm.isin(t.index)]).groupby("storm").d0.min()
    cw, sw = M.fit_counts(tr, W), M.fit_severity(tr, W); issue = {i: pd.Timestamp(contact[i]) - pd.Timedelta(days=1) for i in t.index}
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(lambda i: (lead.gfs_rain(issue[i]), lead.nhc_forecast(i, issue[i])), t.index))
    rows = []
    for i, x in t.iterrows():
        ep = lead.forecast_rows(i, issue[i], rain, clim)
        ok = ep is not None and len(ep)
        rows.append({"storm": x["name"], "issued": f"{issue[i]:%Y-%m-%d}", "actual": int(x.claims),
                     "forecast": round(float(M.predict(ep, cw, sw, W)[0].sum() * np.exp(calw["log_mean"]))) if ok else None, "pol": float(ep.pol.sum()) if ok else 0})
    r = pd.DataFrame(rows); r2 = r[r.forecast.notna() & (r["pol"] >= M.MIN_STORM_POLICIES) & (r.forecast >= 100)]
    res["before_landfall"] = {"storms": rows, "no_forecast_available": int(r.forecast.isna().sum()), "scored": summary(r2.actual, r2.forecast) if len(r2) > 2 else None}
    res["largest_storms"] = [{"storm": x["name"] or i, "year": int(x.year), "actual": int(x.claims), "after_storm": round(float(best[i])),
                              "with_3_days_of_claims": round(float(M.update(x.pred, x.open3, 3, cal)[0][0]))} for i, x in g.sort_values("claims", ascending=False).head(12).iterrows()]
    a, m3, bl = res["after_storm"], res["with_early_claims"][3], res["before_landfall"]["scored"] or {"within_3x": 0, "rank": 0}
    sb = res["small_book"]["5% book, day 3"]
    dec = {"A1_beats_both_baselines_and_55pct_within_2x": a["model"]["typical_factor"] < min(a[k]["typical_factor"] for k in base) and a["model"]["within_2x"] >= .55,
           "A2_top2pct_holds_70pct_and_beats_baselines": res["claims_in_top_2pct_of_rows"]["model"] >= max(.70, *(top(v) for v in base.values())),
           "A3_range_covers_70_to_90pct": .70 <= res["range_80_coverage"] <= .90,
           "A4_day3_typical_error_20pct_and_85pct_within_1.5x": m3["combined"]["typical_factor"] <= 1.20 and m3["combined"]["within_1.5x"] >= .85,
           "A5_5pct_book_combined_beats_either_alone_day3": sb["combined"] < min(sb["claims_only"], sb["forecast_only"]),
           "A6_before_landfall_50pct_within_3x_and_rank_0.6": bl["within_3x"] >= .5 and bl["rank"] >= .6}
    res["decision"] = {k: bool(v) for k, v in dec.items()}
    print(json.dumps(res, indent=1, default=float))
    if not DEV:
        M.OUT.mkdir(parents=True, exist_ok=True); (M.OUT / "forecast_check.json").write_text(json.dumps(res, indent=1, default=float))


if __name__ == "__main__":
    main()
