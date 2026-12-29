"""
API routes for the free public data integrations: satellite pass timing,
river gauges, and (added below as they land) the event library and event
watch. Kept out of main.py so each integration stays self-contained.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import requests
from fastapi import APIRouter, HTTPException, Query

from pipeline.config import EVENTS

router = APIRouter(prefix="/api")
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "outputs"


def _parse_bbox(bbox: str) -> list[float]:
    try:
        vals = [float(v) for v in bbox.split(",")]
    except ValueError:
        raise HTTPException(400, "bbox must be minlon,minlat,maxlon,maxlat")
    if len(vals) != 4 or not (-180 <= vals[0] < vals[2] <= 180 and -90 <= vals[1] < vals[3] <= 90):
        raise HTTPException(400, "bbox must be minlon,minlat,maxlon,maxlat with min < max")
    if (vals[2] - vals[0]) > 5 or (vals[3] - vals[1]) > 5:
        raise HTTPException(400, "bbox too large (max 5 degrees per side)")
    return vals


def _event_bbox(event_id: str) -> list[float]:
    ev = EVENTS.get(event_id)
    if not ev:
        raise HTTPException(404, f"Unknown event '{event_id}'.")
    return ev["bbox"]


# ── Satellite passes ─────────────────────────────────────────────────────────

@router.get("/passes")
def passes(bbox: str = Query(..., description="minlon,minlat,maxlon,maxlat"),
           lookback_days: int = Query(40, ge=7, le=120),
           engine: bool = Query(False, description="also check Earth Engine ingestion")):
    """When Sentinel-1/2 last imaged this box and when the next radar pass is
    expected. Source: Copernicus Data Space STAC (free, no account)."""
    from backend.passes import pass_report
    try:
        return pass_report(_parse_bbox(bbox), lookback_days, check_engine=engine)
    except requests.RequestException as e:
        raise HTTPException(502, f"Copernicus catalogue unavailable: {e}")


@router.get("/events/{event_id}/passes")
def event_passes(event_id: str, engine: bool = False):
    from backend.passes import pass_report
    try:
        return pass_report(_event_bbox(event_id), check_engine=engine)
    except requests.RequestException as e:
        raise HTTPException(502, f"Copernicus catalogue unavailable: {e}")


# ── River gauges ─────────────────────────────────────────────────────────────

@router.get("/gauges")
def gauges(bbox: str = Query(..., description="minlon,minlat,maxlon,maxlat")):
    """Live NOAA river gauges in the box: observed and forecast stage with the
    official NWS flood category. US only (NOAA NWPS)."""
    from backend.gauges import gauges_in_bbox, live_status_summary
    try:
        gs = gauges_in_bbox(_parse_bbox(bbox))
    except requests.RequestException as e:
        raise HTTPException(502, f"NOAA gauge service unavailable: {e}")
    return {"summary": live_status_summary(gs), "gauges": gs,
            "source": "NOAA National Water Prediction Service"}


@router.get("/events/{event_id}/gauges")
def event_gauges(event_id: str):
    """Peak stage at each gauge during a past event, plus the validation of
    gauge-anchored depth against USGS high water marks when it has been run."""
    from backend.gauges import event_gauge_peaks
    ev = EVENTS.get(event_id)
    if not ev:
        raise HTTPException(404, f"Unknown event '{event_id}'.")
    start = date.fromisoformat(ev["event_date"]) - timedelta(days=5)
    end = date.fromisoformat(ev["event_date"]) + timedelta(days=21)
    try:
        peaks = event_gauge_peaks(ev["bbox"], start.isoformat(), end.isoformat())
    except requests.RequestException as e:
        raise HTTPException(502, f"NOAA gauge service unavailable: {e}")
    validation = None
    vpath = OUTPUT_DIR / f"gauge_depth_check_{event_id}.json"
    if vpath.exists():
        v = json.loads(vpath.read_text())
        validation = {"method": v.get("method"), "summaries": v.get("summaries"),
                      "sar_detector_same_marks_50m": v.get("sar_detector_same_marks_50m"),
                      "caveats": v.get("caveats")}
    return {"event_id": event_id, "window": [start.isoformat(), end.isoformat()],
            "gauges": [g for g in peaks if g.get("peak_stage_ft") is not None],
            "validation": validation}


# ── Flood event library: historical analogs ──────────────────────────────────

EVENT_CAUSE = {"harvey": "hurricane", "brazos": "hurricane", "lismore": "heavy rain"}
# The library and the backtest date events by when the STORM began (FEMA incident start),
# not by when the radar analysis window opens (ev["event_date"], days later). Rainfall and
# season must be computed from the storm start or the wettest days fall outside the window.
EVENT_STORM_START = {"harvey": "2017-08-23", "brazos": "2017-08-23", "lismore": "2022-02-23"}


@router.get("/analogs")
def analogs(lat: float = Query(..., ge=-90, le=90), lon: float = Query(..., ge=-180, le=180),
            date: Optional[str] = Query(None, description="when the storm/flood BEGAN (not the radar window)"), cause: Optional[str] = None,
            flooded_km2: Optional[float] = None, duration_days: Optional[float] = None,
            k: int = Query(8, ge=1, le=25)):
    """Most similar past floods, with their real outcomes where known."""
    from backend.event_library import find_analogs, event_rain_mm
    return find_analogs(lat, lon, date, cause, flooded_km2, duration_days, k=k,
                        rain_mm=event_rain_mm(lat, lon, date))


@router.get("/events/{event_id}/analogs")
def event_analogs(event_id: str, k: int = Query(8, ge=1, le=25)):
    from backend.event_library import find_analogs, event_rain_mm
    ev = EVENTS.get(event_id)
    if not ev:
        raise HTTPException(404, f"Unknown event '{event_id}'.")
    start = EVENT_STORM_START.get(event_id, ev["event_date"])
    return find_analogs(ev["lat"], ev["lon"], start, EVENT_CAUSE.get(event_id), k=k,
                        rain_mm=event_rain_mm(ev["lat"], ev["lon"], start))


@router.get("/library/stats")
def library_stats():
    from backend.event_library import library_stats as stats
    return stats()


# ── Event watch and pre-event exposure ───────────────────────────────────────

@router.get("/watch")
def watch():
    """Active tropical cyclones (NHC) and recently declared flood-type disasters (FEMA)."""
    from backend.event_watch import watch_summary
    return watch_summary()


@router.get("/portfolio/{portfolio_id}/storm-exposure")
def portfolio_storm_exposure(portfolio_id: str):
    """Which of this portfolio's properties sit inside an active storm's 5-day cone."""
    from backend.database import get_portfolio
    from backend.event_watch import portfolio_storm_exposure as exposure
    props = get_portfolio(portfolio_id)
    if not props:
        raise HTTPException(404, f"Portfolio '{portfolio_id}' not found.")
    try:
        return exposure(props)
    except requests.RequestException as e:
        raise HTTPException(502, f"NHC unavailable: {e}")


@router.get("/events/{event_id}/cone-replay")
def cone_replay(event_id: str, storm: str = Query(..., pattern=r"^[a-zA-Z]{2}\d{6}$"),
                advisories: str = Query("008,012,016,020,024")):
    """Replay historical NHC cones over an event's properties: how early would
    each property have been flagged as in the storm's path?"""
    from backend.database import load_event_data
    from backend.event_watch import archived_cone, exposure_in_rings
    df = load_event_data(event_id)
    if df is None:
        raise HTTPException(404, f"No data for event '{event_id}'.")
    props = df[["property_id", "latitude", "longitude"]].to_dict("records")
    out = []
    for adv in [a.strip() for a in advisories.split(",") if a.strip()][:12]:
        try:
            cone = archived_cone(storm, adv)
        except requests.RequestException:
            out.append({"advisory": adv, "error": "not in NHC archive"})
            continue
        e = exposure_in_rings(props, cone)
        out.append({"advisory": adv, "n_in_cone": e["n_in_cone"], "n_total": e["n_total"]})
    return {"event_id": event_id, "storm": storm, "replay": out}


# ── Storm calibration from settled claims ────────────────────────────────────

@router.post("/portfolio/{portfolio_id}/calibrate-losses")
def calibrate_losses(portfolio_id: str, body: dict):
    """Learn this storm's dollar scale from settled claims and rescale the
    book's loss estimates. Body: {"settled": [{"policy_number" | "property_id",
    "paid_amount": 12345.0}, ...]}. paid_amount = the BUILDING payment (contents are
    not yet calibrated)."""
    from backend.database import (get_analysis_results, save_analysis_results,
                                  get_analysis_meta, save_analysis_meta)
    from backend.loss_calibration import storm_factor, match_rows, apply_factor
    rows = get_analysis_results(portfolio_id, "live")
    if not rows or not any(r.get("severity_mid_usd") is not None for r in rows):
        raise HTTPException(404, "No live analysis with loss estimates for this portfolio. Run live analysis first.")
    settled = body.get("settled") or []
    if not isinstance(settled, list) or not settled:
        raise HTTPException(400, "Provide a non-empty 'settled' list.")
    pred, paid, ids = match_rows(rows, settled[:50000])
    res = storm_factor(pred, paid, trained=any(r.get("net_payment_model") for r in rows))
    if not res["ok"]:
        raise HTTPException(422, f"{res['reason']} (matched {res['n']} of {len(settled)}).")
    totals = apply_factor(rows, res["factor"], ids)
    save_analysis_results(portfolio_id, "live", [r for r in rows if r.get("impact_class")])
    meta = get_analysis_meta(portfolio_id, "live") or {}
    exp = meta.get("exposure") or {}
    exp.update(totals)
    exp["storm_calibration"] = {"factor": res["factor"], "range80": res["range80"], "n_settled": res["n"]}
    meta["exposure"] = exp
    save_analysis_meta(portfolio_id, "live", meta)
    return {**res, "matched": res["n"], "submitted": len(settled), "new_totals": totals,
            "note": ("Early settlements are often the smaller claims, so this factor can start low. Add more "
                     "settled claims as they close. On 2020-2025 storms the total was typically within 20% after "
                     "10 settled claims, 15% after 50 and 8% after 200.")}


# ── NOAA post-storm aerial imagery ───────────────────────────────────────────

@router.get("/imagery/post-storm")
def post_storm_imagery(lat: float = Query(..., ge=-90, le=90), lon: float = Query(..., ge=-180, le=180),
                       date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$",
                                         description="when the storm/flood began")):
    """Post-storm aerial photos (NOAA, ~30 cm) that actually cover this point,
    earliest first. Empty when no flight covered it (not the same as dry)."""
    from backend.eri import flights_for
    return flights_for(lat, lon, date)


@router.get("/imagery/tile/{code}/{z}/{x}/{y}")
def post_storm_tile(code: str, z: int, x: int, y: int):
    """One NOAA tile, fetched through our server. Only catalogued layers."""
    from fastapi.responses import Response
    from backend.eri import fetch_tile
    t = fetch_tile(code, z, x, y)
    if t is None:
        raise HTTPException(404, "Unknown layer or tile unavailable.")
    return Response(content=t[0], media_type=t[1], headers={"Cache-Control": "public, max-age=86400"})


# ── Storm claims forecast ────────────────────────────────────────────────────

_FC: dict = {}


def _live_forecast(storm_id: str) -> dict:
    """Forecast for an active storm, reused for three hours."""
    import time
    from pipeline.forecast.live import forecast
    k = (storm_id, int(time.time() // 10800))
    if k not in _FC:
        try:
            r = forecast(storm_id)
        except (requests.RequestException, RuntimeError, KeyError) as e:
            raise HTTPException(502, f"Forecast inputs unavailable: {type(e).__name__}")
        except Exception as e:  # noqa: BLE001 - Earth Engine errors have many types
            raise HTTPException(503, f"Forecast could not run: {type(e).__name__}")
        if not r.get("available"):
            return r                      # try again next time
        for old in [x for x in _FC if x[1] != k[1]]:
            _FC.pop(old, None)
        _FC[k] = r
    return _FC[k]


def _replays() -> list[dict]:
    p = OUTPUT_DIR / "forecast" / "replays.json"
    return json.loads(p.read_text())["storms"] if p.exists() else []


def _replay(storm_id: str) -> dict:
    s = next((x for x in _replays() if x["storm_id"] == storm_id.upper()), None)
    if s is None:
        raise HTTPException(404, f"No replay for storm '{storm_id}'.")
    return s


@router.get("/forecast")
def forecast_index():
    """Active Atlantic storms that can be forecast, past storms that can be
    replayed, and the locked-test results behind both."""
    from backend.event_watch import active_storms
    try:
        act = [{"storm_id": s["id"].upper(), "name": s["name"], "classification": s["classification"], "intensity_kt": s["intensity_kt"]}
               for s in active_storms(with_cones=False) if str(s.get("id", "")).lower().startswith("al")]
        err = None
    except (requests.RequestException, ValueError):
        act, err = [], "NHC is not reachable right now."
    chk = OUTPUT_DIR / "forecast" / "forecast_check.json"
    c = json.loads(chk.read_text()) if chk.exists() else None
    sg = OUTPUT_DIR / "forecast" / "surge_check.json"
    g = json.loads(sg.read_text()) if sg.exists() else None
    return {"active": act, "error": err,
            "replays": [{k: s[k] for k in ("storm_id", "name", "year", "actual", "after", "before")} for s in _replays()],
            "tested": c and {"years": c["test"], "after_storm": c["after_storm"]["model"], "tropical": c["after_storm"]["model_tropical_only"],
                             "lookup_table": c["after_storm"]["lookup_table"], "day3": c["with_early_claims"]["3"]["combined"],
                             "before_landfall": g["S"]["before_landfall"]["surge"] if g else c["before_landfall"]["scored"],
                             "before_landfall_without_surge": c["before_landfall"]["scored"],
                             "season_2026": g and {**g["N"]["storms"]["shipped"], "lookup_within_2x": g["N"]["storms"]["lookup_table"]["within_2x"]}, "no_forecast_available": c["before_landfall"]["no_forecast_available"],
                             "storms_total": len(c["before_landfall"]["storms"])}}


@router.get("/forecast/live/{storm_id}")
def forecast_live(storm_id: str):
    """Expected NFIP claims by county for an active storm (runs in about a minute the first time)."""
    import re
    if not re.match(r"^AL\d{6}$", storm_id.upper()):
        raise HTTPException(400, "Only Atlantic storms (ALnnyyyy) are supported.")
    return _live_forecast(storm_id.upper())


@router.get("/forecast/replay/{storm_id}")
def forecast_replay(storm_id: str):
    """A 2019-2025 storm as forecast by a model trained only on 1997-2018."""
    return _replay(storm_id)


@router.get("/forecast/{kind}/{storm_id}/map")
def forecast_map(kind: str, storm_id: str, stage: str = Query("after", pattern="^(after|before|actual)$")):
    from pipeline.forecast.live import shapes_geojson
    if kind == "live":
        rows = forecast_live(storm_id).get("counties", [])
    elif kind == "replay":
        i = {"after": 2, "actual": 3, "before": 4}[stage]
        rows = [{"fips": c[0], "name": c[1], "claims": c[i] or 0, "policies": c[5]} for c in _replay(storm_id)["counties"]]
    else:
        raise HTTPException(404, "kind must be live or replay")
    return shapes_geojson(rows)


@router.get("/forecast/{kind}/{storm_id}/portfolio/{portfolio_id}")
def forecast_portfolio(kind: str, storm_id: str, portfolio_id: str):
    """Expected claims in this book: county claim rate x properties insured there."""
    import numpy as np
    from backend.database import get_portfolio
    props = get_portfolio(portfolio_id)
    if not props:
        raise HTTPException(404, f"Portfolio '{portfolio_id}' not found.")
    if kind == "live":
        f = forecast_live(storm_id)
        return book_forecast(props, f) if f.get("available") else f
    if kind != "replay":
        raise HTTPException(404, "kind must be live or replay")
    s = _replay(storm_id)
    return _book(props, {c[0]: (c[1], c[2] / c[5]) for c in s["counties"]},
                 {"0.1": float(np.log(s["after_low"] / s["after"])), "0.9": float(np.log(s["after_high"] / s["after"]))})


def book_forecast(props: list, f: dict) -> dict:
    """Expected claims in one book from a live forecast."""
    from pipeline.forecast import model as M
    return _book(props, {c["fips"]: (c["name"], c["rate"]) for c in f["counties"]}, M.load("surge")[2]["lead_quantiles"])


def _book(props, rate, q) -> dict:
    from collections import Counter
    from pipeline.forecast.live import band, county_of
    pts = [(float(p["latitude"]), float(p["longitude"])) for p in props if p.get("latitude") and p.get("longitude")]
    n = Counter(county_of(a, b) for a, b in pts)
    rows = [{"fips": k, "name": rate[k][0], "properties": v, "rate": round(rate[k][1], 5), "claims": round(rate[k][1] * v, 2)}
            for k, v in n.items() if k in rate]
    tot = sum(r["claims"] for r in rows); lo, hi = band(tot, q) if tot else (0, 0)
    return {"available": True, "properties": len(pts), "in_affected_counties": sum(r["properties"] for r in rows),
            "expected_claims": round(tot, 1), "low": round(lo, 1), "high": round(min(hi, len(pts)), 1),
            "counties": sorted(rows, key=lambda r: -r["claims"]),
            "assumption": "Uses the average NFIP policyholder's claim rate in each county. A book with higher or lower flood risk will differ."}


@router.post("/forecast/early-claims")
def forecast_early_claims(body: dict):
    """Update a forecast with claims opened so far.
    Body: {"forecast": 1200, "opened": 340, "day": 3|7|14, "before_landfall": false}"""
    from pipeline.forecast import model as M
    try:
        f, o, day = float(body["forecast"]), float(body["opened"]), int(body["day"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "Provide numbers for forecast, opened and day.")
    if day not in (3, 7, 14) or not (0 < f <= 1e7) or not (0 <= o <= 1e7):
        raise HTTPException(400, "day must be 3, 7 or 14; forecast must be above 0 and opened at least 0.")
    loaded = M.load("weather")
    if loaded is None or M.load("surge") is None:
        raise HTTPException(503, "The forecast model is not installed.")
    meta = loaded[2]; cal = dict(meta["calibration"], log_mean=0.0)       # `forecast` is already centred
    if body.get("before_landfall"):
        cal["log_sd"] = max(cal["log_sd"], M.load("surge")[2]["lead_log_sd"])
    b, lo, hi = M.update(f, o, day, cal)
    return {"final": round(float(b[0]), 1), "low": round(float(lo[0]), 1), "high": round(float(hi[0]), 1),
            "typically_reported_by_now": round(float(2.718281828 ** cal["reporting"][str(day)]["log_share"]), 2)}
