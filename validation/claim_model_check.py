#!/usr/bin/env python3
"""Per-claim payment model vs the shipped loss calculation, on storms neither has seen.
Protocol: docs/PREREG_FORECAST.md (part B). Run once."""
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "pipeline")]
import loss_model as lm  # noqa: E402
from pipeline import claim_model as cm  # noqa: E402
from pipeline.forecast.exposure import zone_group  # noqa: E402
from policy_terms import DEDUCTIBLE_CODES, PolicyTerms  # noqa: E402

COLS = ["dateOfLoss", "floodEvent", "buildingPropertyValue", "buildingReplacementCost", "totalBuildingInsuranceCoverage",
        "amountPaidOnBuildingClaim", "interiorWaterDepth", "exteriorWaterDepth", "basementEnclosureCrawlspaceType", "occupancyType",
        "numberOfFloorsInTheInsuredBuilding", "elevatedBuildingIndicator", "originalConstructionDate", "postFIRMConstructionIndicator",
        "primaryResidenceIndicator", "ratedFloodZone", "buildingDeductibleCode", "replacementCostBasis"]
TERMS_UNKNOWN = ["log_acv", "log_rc", "acv_rc", "itv", "deductible", "rc_basis", "zone", "post_firm", "primary"]


def claims(y0, y1):
    d = pq.read_table(ROOT / "outputs/forecast_cache/claims.parquet", columns=COLS,
                      filters=[("dateOfLoss", ">=", date(y0, 1, 1)), ("dateOfLoss", "<=", date(y1, 12, 31))]).to_pandas().reset_index(drop=True)
    d["paid"] = pd.to_numeric(d.amountPaidOnBuildingClaim, errors="coerce").clip(lower=0)
    d["limit"] = d.totalBuildingInsuranceCoverage.astype(float); d["ded"] = d.buildingDeductibleCode.astype(str).str.strip().str.upper().map(DEDUCTIBLE_CODES)
    yr = pd.to_datetime(d.dateOfLoss).dt.year; acv, rc = d.buildingPropertyValue.astype(float), d.buildingReplacementCost.astype(float)
    age = yr - pd.to_datetime(d.originalConstructionDate, errors="coerce").dt.year
    X = pd.DataFrame({"int_in": d.interiorWaterDepth.where(d.interiorWaterDepth.between(1, 240)), "ext_in": d.exteriorWaterDepth.where(d.exteriorWaterDepth.between(1, 240)),
                      "log_acv": np.log(acv.where(acv > 0)), "log_rc": np.log(rc.where(rc > 0)), "log_limit": np.log(d.limit.where(d.limit > 0)),
                      "acv_rc": acv / rc.where(rc > 0), "itv": np.minimum(d.limit / rc.where(rc > 0), 3), "rc_basis": (d.replacementCostBasis == "R") * 1.0,
                      "deductible": d.ded, "occupancy": d.occupancyType.replace({11: 1, 12: 2, 13: 3, 14: 4, 15: 3, 16: 3}),
                      "basement": d.basementEnclosureCrawlspaceType.fillna(0), "floors": d.numberOfFloorsInTheInsuredBuilding,
                      "elevated": d.elevatedBuildingIndicator, "post_firm": d.postFIRMConstructionIndicator, "primary": d.primaryResidenceIndicator,
                      "zone": pd.Series(zone_group(d.ratedFloodZone)).map({"X": 0, "A": 1, "V": 2}), "age": age.where(age.between(0, 200))}).astype(float)[cm.FEATURES]
    ok = ((acv > 10000) & (rc > 10000) & (d.limit > 0) & d.ded.notna() & d.replacementCostBasis.isin(["R", "A"]) & d.paid.notna()
          & (X.int_in.notna() | X.ext_in.notna()) & (d.floodEvent != "Hurricane Helene")).to_numpy()
    return d[ok].reset_index(drop=True), X[ok].reset_index(drop=True)


def shipped(d, X, full, workers=4):
    with ProcessPoolExecutor(workers) as ex:
        k = np.array_split(np.arange(len(d)), workers * 4)
        return np.concatenate(list(ex.map(_shipped, [d.iloc[i] for i in k], [X.iloc[i] for i in k], [full] * len(k))))


def _shipped(d, X, full):
    m = lm.load_model(); out = []
    for r, x in zip(d.itertuples(), X.itertuples()):
        basis, dep = ("above_first_floor", x.int_in) if x.int_in == x.int_in else ("above_ground", x.ext_in)
        t = PolicyTerms(limit=r.limit, deductible=float(r.ded), valuation="RCV" if x.rc_basis else "ACV", acv_value=float(r.buildingPropertyValue),
                        replacement_cost=float(r.buildingReplacementCost)) if full else PolicyTerms(limit=r.limit)
        out.append(lm.expected_loss(dep / 12, 0.0, t, coverage="building", depth_basis=basis,
                                    segment=lm.segment_for(str(r.occupancyType), x.basement in (1, 2)), model=m)["mid"])
    return np.array(out, float)


def main():
    dev = "--dev" in sys.argv                    # harness check on training years; writes nothing
    td, tX = claims(2016, 2020 if dev else 2023); d, X = claims(2021, 2021) if dev else claims(2024, 2025)
    m = cm.fit(tX, td.paid.to_numpy(), td.limit.to_numpy())
    ev = d.floodEvent.where(d.floodEvent.notna() & (d.floodEvent != ""), "unnamed").to_numpy(); act, lim = d.paid.to_numpy(), d.limit.to_numpy()
    big = [e for e, n in pd.Series(ev).value_counts().items() if n >= 300]
    res = {"n_train": len(td), "n_test": len(d), "events": {e: int((ev == e).sum()) for e in big}, "scenarios": {}}
    rng = np.random.default_rng(0)
    for sc, full in (("all_terms_known", True), ("limit_and_building_only", False)):
        Z = X.copy()
        if not full:
            Z[TERMS_UNKNOWN] = np.nan
        new, old = np.clip(m.predict(Z), 0, 1) * lim, shipped(d, X, full)
        met = lambda p, k=slice(None): {"nmae": round(float(np.abs(p[k] - act[k]).sum() / act[k].sum()), 3), "agg": round(float(p[k].sum() / act[k].sum()), 3),  # noqa: E731
                                        "rank": round(float(pd.Series(p[k]).corr(pd.Series(act[k]), method="spearman")), 3)}
        groups = [np.where(ev == e)[0] for e in np.unique(ev)]; diff = []
        for _ in range(1000):
            i = np.concatenate([groups[g] for g in rng.integers(0, len(groups), len(groups))])
            diff.append((np.abs(new[i] - act[i]).sum() - np.abs(old[i] - act[i]).sum()) / act[i].sum())
        res["scenarios"][sc] = {"new": met(new), "shipped": met(old), "nmae_diff_ci95_by_event": np.round(np.percentile(diff, [2.5, 97.5]), 3).tolist(),
                                "by_event": {e: {"new": met(new, ev == e), "shipped": met(old, ev == e)} for e in big}}
    s = res["scenarios"].values(); p = res["scenarios"]["limit_and_building_only"]["by_event"]
    dec = {"B1_lower_error_ci_below_0_both": all(x["nmae_diff_ci95_by_event"][1] < 0 for x in s),
           "B2_better_ranking_both": all(x["new"]["rank"] > x["shipped"]["rank"] for x in s),
           "B3_event_totals_within_30pct": f"{sum(abs(v['new']['agg'] - 1) <= .3 for v in p.values())}/{len(p)} (need >= 60%)"}
    dec["B3_pass"] = sum(abs(v["new"]["agg"] - 1) <= .3 for v in p.values()) >= .6 * len(p)
    dec["pass"] = bool(dec["B1_lower_error_ci_below_0_both"] and dec["B2_better_ranking_both"] and dec["B3_pass"])
    res["decision"] = dec
    print(json.dumps(res, indent=1))
    if dev:
        return
    (ROOT / "outputs/forecast").mkdir(exist_ok=True); (ROOT / "outputs/forecast/claim_payment_check.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
