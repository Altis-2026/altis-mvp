"""Build everything the server needs: python -m pipeline.forecast.train

1. storm replays from the LOCKED-TEST model (trained 1997-2018), so a replayed
   2019-2025 storm was never seen by the model that forecasts it
2. the production weather model, retrained on every year, 1997-2025
3. small county files (names, shapes, policies in force, claim history)
"""
import gzip
import json
import struct
import warnings
import zipfile

import numpy as np
import pandas as pd

from . import dataset as D, lead, model as M, surge as G
from .sources import CACHE, LIVE, counties, rain_matrix, tracks


def county_files(clim):
    import sys
    sys.path.insert(0, str(M.ROOT))
    from backend.event_watch import polygons_from_shp
    c = counties()
    z = zipfile.ZipFile(CACHE / "cty" / "cb_2020_us_county_20m.zip"); n = [x for x in z.namelist() if x.endswith(".shp")][0]
    shp, dbf = z.read(n), z.read(n[:-3] + "dbf")
    hdr, rec = struct.unpack("<HH", dbf[8:12]); fields, off, p = {}, 1, 32
    while dbf[p] != 0x0D:
        fields[dbf[p:p + 11].split(b"\0")[0].decode()] = (off, dbf[p + 16]); off += dbf[p + 16]; p += 32
    get = lambda i, f: dbf[hdr + i * rec + fields[f][0]:hdr + i * rec + sum(fields[f])].decode("utf8", "ignore").strip()  # noqa: E731
    keep, names, shapes, pos, i = set(c.fips), {}, {}, 100, 0
    while pos + 8 <= len(shp):
        ln = struct.unpack(">i", shp[pos + 4:pos + 8])[0] * 2
        f = get(i, "GEOID")
        if f in keep:
            names[f] = get(i, "NAME")
            shapes[f] = [[(round(x, 3), round(y, 3)) for x, y in r] for r in polygons_from_shp(b"\0" * 100 + shp[pos:pos + 8 + ln])]
        pos += 8 + ln; i += 1
    LIVE.mkdir(parents=True, exist_ok=True)
    (LIVE / "county_shapes.json.gz").write_bytes(gzip.compress(json.dumps(shapes, separators=(",", ":")).encode(), mtime=0))
    csv = lambda d, nm, **k: (LIVE / nm).write_bytes(gzip.compress(d.to_csv(**k).encode(), mtime=0))  # noqa: E731
    csv(c.assign(name=c.fips.map(names).fillna(c.fips), clim=c.fips.map(clim)).round(5), "counties.csv.gz", index=False)
    x = D.county_exposure(); x = x[x.date == x.date.max()].drop(columns="date")
    csv(x, "county_exposure.csv.gz", index=False)
    y = D.county_year_claims(); csv(y[y.index.isin(keep)], "county_year_claims.csv.gz")


def replays(d, rain, clim):
    """Named 2019-2025 storms as the locked-test model forecast them."""
    chk = json.loads((LIVE / "forecast_check.json").read_text()); sck = json.loads((LIVE / "surge_check.json").read_text())["S"]
    tr, te = d[d.year <= 2018], d[d.year > 2018].reset_index(drop=True)
    F, W = D.FEATURES, M.WEATHER_FEATURES
    WS, trk = W + G.FEATURES, tracks()
    n, u = M.oof(tr.reset_index(drop=True), F); cal = M.calibrate(M.scored(M.storm_table(tr, n, u)))
    c, s = M.fit_counts(tr, F), M.fit_severity(tr, F); cw = M.fit_counts(tr, WS)
    n, u = M.oof(tr.reset_index(drop=True), WS); calw = M.calibrate(M.scored(M.storm_table(tr, n, u)))
    p, u = M.predict(te, c, s, F); g = M.scored(M.storm_table(te, p, u)); g = g[g.name.notna()]
    k, ku = np.exp(cal["log_mean"]), np.exp(cal["usd_q"][0.5])
    # the replays must reproduce the published test numbers exactly
    pub = {(x["storm"], x["year"]): x["after_storm"] for x in chk["largest_storms"] if isinstance(x["storm"], str) and not x["storm"].startswith("W")}
    for (nm, y), v in pub.items():
        mine = float(g[(g.name == nm) & (g.year == y)].pred.iloc[0] * k)
        assert abs(mine - v) <= 1, (nm, y, v, mine)
    lead_pub = {x["id"]: x for x in sck["storms"] if x["surge_input"] in ("nhc", "physics")}
    nm = counties().set_index("fips").state; names = pd.read_csv(LIVE / "counties.csv.gz", dtype={"fips": str}).set_index("fips").name
    out, te = [], te.assign(p=p * k)
    for i, x in g.sort_values("claims", ascending=False).iterrows():
        q = te[te.group == i].groupby("fips").agg(after=("p", "sum"), actual=("claims", "sum"), pol=("pol", "max"))
        r = {"storm_id": i, "name": x["name"].title(), "year": int(x.year), "actual": int(x.claims), "paid": round(float(x.paid)),
             "after": round(float(x.pred * k)), "after_low": round(float(x.pred * np.exp(cal["claims_q"][0.1]))), "after_high": round(float(x.pred * np.exp(cal["claims_q"][0.9]))),
             "after_usd": round(float(x.pred_usd * ku)), "after_usd_low": round(float(x.pred_usd * np.exp(cal["usd_q"][0.1]))), "after_usd_high": round(float(x.pred_usd * np.exp(cal["usd_q"][0.9]))),
             "opened": {str(j): int(x[f"open{j}"]) for j in (3, 7, 14)}, "updated": {}, "before": None}
        for j in (3, 7, 14):
            b, lo, hi = M.update(x.pred, x[f"open{j}"], j, cal); r["updated"][str(j)] = [round(float(v[0])) for v in (b, lo, hi)]
        L = lead_pub.get(i)
        if L:
            iss = pd.Timestamp(L["issued"]); ep = lead.forecast_rows(i, iss, rain, clim)
            f = lead.nhc_forecast(i, iss); ep = G.attach(ep, G.forecast_features(i, iss, pd.concat([trk[(trk.storm == i) & (trk.t < f.t.min())], f]))[0])
            f = ep.assign(n=cw.predict(ep[WS]) * ep.pol * np.exp(calw["log_mean"])).groupby("fips").n.sum()
            assert abs(f.sum() - L["surge"]) <= 1, (L, f.sum())
            r["before"], r["before_issued"], r["before_no_surge"] = round(float(f.sum())), L["issued"], round(L["shipped"]); q["before"] = f
        if "before" not in q:
            q["before"] = np.nan
        q = q[(q.after >= 0.5) | (q.actual > 0) | (q.before >= 0.5)].sort_values("actual", ascending=False)
        r["counties"] = [[f, f"{names[f]}, {nm[f]}", round(float(v.after), 1), int(v.actual), None if pd.isna(v.before) else round(float(v.before), 1), int(v["pol"])] for f, v in q.iterrows()]
        out.append(r)
    (LIVE / "replays.json").write_text(json.dumps({"county_columns": ["fips", "name", "after", "actual", "before", "policies"], "storms": out}, separators=(",", ":")))
    print("replays:", len(out), "storms; totals match the published test")


def production(d, name="weather", feats=None):
    """Retrain on every year and store ranges. `weather` is rain and wind only; `surge` adds coastal flooding."""
    W = feats or M.WEATHER_FEATURES
    n, u = M.oof(d, W); g = M.scored(M.storm_table(d, n, u)); cal = M.calibrate(g)
    chk = json.loads((LIVE / "surge_check.json").read_text())["S"]["storms"]; key = "surge" if name == "surge" else "shipped"
    s = [x for x in chk if x["surge_input"] in ("nhc", "physics") and x["pol"] >= M.MIN_STORM_POLICIES and x["shipped"] >= 100]
    e = M.logerr([x["actual"] for x in s], [x[key] for x in s])
    r = np.abs(M.logerr(g.claims, g.pred * np.exp(cal["log_mean"])))
    M.save(name, M.fit_counts(d, W), M.fit_severity(d, W), cal, W,
           {"trained_on": "1997-2025", "rows": len(d), "claims": int(d.claims.sum()),
            "lead_quantiles": {str(q): float(np.quantile(e, q)) for q in (.1, .5, .9)}, "lead_log_sd": float(e.std()), "lead_n_storms": len(s),
            "held_out_storms_all_years": {"n": len(g), "typical_factor": round(float(np.exp(np.median(r))), 2), "within_2x": round(float((r < np.log(2)).mean()), 3)}})
    print(name, "saved;", len(g), "storms in calibration; lead quantiles", np.exp(np.quantile(e, [.1, .5, .9])).round(2))


if __name__ == "__main__":
    warnings.filterwarnings("ignore")
    rain = rain_matrix(); rain.index = rain.index.astype("datetime64[ns]"); clim = D.climatology(rain)
    county_files(clim)
    d = pd.read_parquet(CACHE / "episodes.parquet")
    p = CACHE / "surge" / "county_surge_track.parquet"
    if not p.exists():
        G.county_surge(tracks()).to_parquet(p)
    d = G.attach(d, pd.read_parquet(p))
    replays(d, rain, clim); production(d, "surge", M.WEATHER_FEATURES + G.FEATURES)       # `weather` stays as tested
