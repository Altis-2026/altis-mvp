"""Storm claims forecast and trained payment model: maths, honesty guards, API."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.main import app
from pipeline import claim_model as cm
from pipeline.forecast import dataset as D, live, model as M

client = TestClient(app)
OUT = Path(__file__).resolve().parent.parent / "outputs" / "forecast"
CAL = {"log_mean": 0.0, "log_sd": 0.8, "reporting": {3: {"log_share": np.log(0.7), "log_sd": 0.17}}}


def test_update_follows_many_claims_and_leans_on_forecast_with_few():
    b, lo, hi = M.update(1000, 7000, 3, CAL)
    assert 9000 < b[0] < 11500 and lo[0] < b[0] < hi[0]          # 7,000 opened at ~70% reported
    b, lo, hi = M.update(20, 0, 3, CAL)
    assert 0 < b[0] < 20 and lo[0] >= 0                          # nothing yet: shrinks, does not collapse


def test_update_never_goes_below_claims_already_open():
    for o in (0, 1, 50, 5000):
        b, lo, hi = M.update(10, o, 3, CAL)
        assert o <= lo[0] <= b[0] <= hi[0]


def test_storms_are_selected_by_forecast_not_outcome():
    g = pd.DataFrame({"pol": [2e5, 2e5], "pred": [50, 500], "claims": [90000, 0]})
    assert M.scored(g).index.tolist() == [1]


def test_history_uses_earlier_years_only(monkeypatch):
    days = pd.date_range("2010-01-01", "2010-12-31"); rain = pd.DataFrame(0.0, index=days.astype("datetime64[ns]"), columns=["48201", "48167"])
    rain.loc["2010-06-10", "48201"] = 90
    y = pd.DataFrame(0, index=["48201", "48167"], columns=range(1978, 2026)); y.loc["48201", 2009] = 100; y.loc["48201", 2010] = 9999
    monkeypatch.setattr(D, "county_year_claims", lambda: y)
    ep = D.assemble(rain, pd.DataFrame(columns=["storm", "name", "t", "lat", "lon", "wind", "r34"]), "2010-03-01", "2010-12-31",
                    clim=pd.Series({"48201": 100.0, "48167": 100.0}))
    assert ep.fips.tolist() == ["48201"]                          # the dry county makes no row
    assert ep.hist_worst.iloc[0] * ep["pol"].iloc[0] == pytest.approx(100)


def test_county_lookup():
    assert live.county_of(29.76, -95.37) == "48201" and live.county_of(-28.8, 153.3) is None


def test_replays_match_the_published_test():
    chk = json.loads((OUT / "forecast_check.json").read_text()); rep = json.loads((OUT / "replays.json").read_text())["storms"]
    by = {(s["name"].upper(), s["year"]): s for s in rep}
    named = [x for x in chk["largest_storms"] if isinstance(x["storm"], str) and not x["storm"].startswith("W")]
    assert len(named) >= 8
    for x in named:
        s = by[(x["storm"], x["year"])]
        assert s["actual"] == x["actual"] and abs(s["after"] - x["after_storm"]) <= 1


def test_payment_model_bounds_and_missing_fields():
    p = cm.predict_payment(limit=250000, depth_floor_ft=3)
    assert 0 < p <= 250000
    assert cm.predict_payment(limit=250000, depth_floor_ft=5) >= p   # never less for deeper water
    assert cm.predict_payment(limit=0, depth_floor_ft=3) is None and cm.predict_payment(limit=250000) is None


def test_net_loss_uses_trained_model_and_keeps_the_old_estimate():
    from backend.live_pipeline import _net_loss
    prop = {"coverage_amount": 250000, "latitude": 29.7, "longitude": -95.4, "terms": {}}
    nsi = {"occtype": "RES1-1SNB", "found_ht": 1.0, "num_story": 1, "med_yr_blt": 1980}
    o = _net_loss(prop, nsi, {"max_depth_ft": 4.0}, 1.0, None)
    assert o["payment_model"] == "trained_on_claims" and o["mid_depth_tables"] > 0
    assert o["low"] <= o["mid"] <= o["high"] <= 250000 and o["claim_p10"] <= o["mid"] <= o["claim_p90"]


def test_net_loss_falls_back_without_the_trained_model(monkeypatch):
    from backend.live_pipeline import _net_loss
    monkeypatch.setattr(cm, "_load", lambda: (None, None))
    o = _net_loss({"coverage_amount": 250000, "latitude": 29.7, "longitude": -95.4}, {}, {"max_depth_ft": 4.0}, 1.0, None)
    assert o["payment_model"] == "depth_tables" and o["mid"] > 0


def test_api(monkeypatch):
    from backend import event_watch
    monkeypatch.setattr(event_watch, "active_storms", lambda with_cones=True: [
        {"id": "al092026", "name": "X", "classification": "Hurricane", "intensity_kt": 80},
        {"id": "ep012026", "name": "Y", "classification": "Hurricane", "intensity_kt": 80}])
    d = client.get("/api/forecast").json()
    assert [s["storm_id"] for s in d["active"]] == ["AL092026"] and len(d["replays"]) == 30 and d["tested"]["years"] == [2019, 2025]
    m = client.get("/api/forecast/replay/AL142024/map?stage=actual").json()
    assert m["features"] and m["features"][0]["geometry"]["type"] == "MultiPolygon"
    r = client.post("/api/forecast/early-claims", json={"forecast": 100, "opened": 60, "day": 3}).json()
    assert r["low"] <= r["final"] <= r["high"] and r["final"] >= 60
    assert client.post("/api/forecast/early-claims", json={"forecast": 100, "opened": 60, "day": 5}).status_code == 400
    assert client.post("/api/forecast/early-claims", json={"forecast": "x"}).status_code == 400
    assert client.get("/api/forecast/live/EP012026").status_code == 400
    assert client.get("/api/forecast/replay/AL012099").status_code == 404


def test_portfolio_share(monkeypatch):
    from backend import database
    monkeypatch.setattr(database, "get_portfolio", lambda pid: [{"latitude": 27.9, "longitude": -82.7}] * 400 + [{"latitude": 39.7, "longitude": -105}])
    b = client.get("/api/forecast/replay/AL142024/portfolio/p").json()
    assert b["properties"] == 401 and b["in_affected_counties"] == 400 and 0 < b["low"] < b["expected_claims"] < b["high"] <= 401


def test_surge_map_is_monotone_and_only_floods_the_coast_it_hits():
    from pipeline.forecast import surge as G
    t = pd.date_range("2024-09-26", periods=30, freq="h")
    def trk(wind): return pd.DataFrame({"t": t, "lat": np.linspace(24, 31, 30), "lon": np.linspace(-85.5, -83.5, 30), "wind": float(wind), "r34": 200.0, "storm": "X", "name": "X"})
    weak, strong = (G.storm_features(trk(w)).set_index("fips") for w in (60, 120))
    assert strong.sg_max.max() > weak.sg_max.max() > 0.3
    assert strong.sg_max["12123"] > 5 * max(strong.sg_max["36103"] - weak.sg_max["36103"], 0.01)      # Big Bend, not Long Island
    assert (strong.sg_flood >= strong.sg_deep - 1e-9).all() and strong.sg_flood.max() <= 1
    far = trk(100).assign(lon=-61.0, lat=20.0)
    assert G.storm_features(far) is None
    e = G.attach(pd.DataFrame({"storm": ["X", None], "fips": ["12123", "17031"]}), strong.reset_index().assign(storm="X"))
    assert e.sg_max[0] > 0 and e.sg_max[1] == 0


def test_track_files_keep_the_storm_size():
    head = "AL, 14, 2024100900, , BEST, 0, 245N, 850W, 130, 920, HU, "
    txt = head + "34, NEQ, 150, 140, 90, 120\n" + head + "64, NEQ, 30, 30, 20, 30\n"
    d = live.parse_best_track(txt, pd.Timestamp("2024-10-10"))
    assert len(d) == 1 and d.r34[0] == 150 and d.lon[0] == -85.0


def test_published_surge_results_match_the_shipped_replays():
    chk = json.loads((OUT / "surge_check.json").read_text()); rep = {s["storm_id"]: s for s in json.loads((OUT / "replays.json").read_text())["storms"]}
    assert all(chk["S"]["decision"].values()) and all(chk["N"]["decision"].values())
    for s in chk["S"]["storms"]:
        if s["id"] in rep and rep[s["id"]]["before"] is not None:
            assert abs(rep[s["id"]]["before"] - s["surge"]) <= 1 and rep[s["id"]]["before_no_surge"] == s["shipped"]
