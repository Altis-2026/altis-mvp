"""
Storm calibration: learn this storm's dollar scale from the first settled
claims and apply it to the rest of the book.

WHY: depth -> dollars differs from storm to storm by a common factor (held-out
storms: total off by 0.73x to 1.33x given the TRUE depth), uniformly across
property type and size, and no public field explains it. Settled payments do.
Validated in docs/PREREG_LOSS_MODEL.md (criterion C4): after 50 / 200 / 1,000
settled claims the storm total was typically within 9% / 6% / 2.5%.

With few claims the raw ratio is noisy, so it is blended with how far earlier
storms landed from the payment model: past-storm evidence dominates at 10 claims
and the storm's own claims dominate by 200. Storms of 2020-2025, each predicted
from earlier years only (validation/loss_blend_check.py): typical miss 20% after
10 claims (38% from claims alone), 15% after 50 (17%), 8% after 200 (8%). With NO
settled claims a past-storm correction did not help, so none is applied.

Always computed against the ORIGINAL (uncalibrated) predictions, so applying a
new batch of settled claims replaces the previous calibration instead of
stacking on it.

CAVEATS carried to the caller: claims that settle first skew small and simple,
so the factor from a handful of early closures can be biased low; the interval
returned is a sampling interval and does not cover that bias.
"""
from __future__ import annotations

import json
from functools import lru_cache

import numpy as np

from backend.database import OUTPUT_DIR

MIN_CLAIMS = 10


@lru_cache(maxsize=1)
def _prior() -> dict:
    """How far past storms landed from the payment model, and the spread of one claim."""
    return json.loads((OUTPUT_DIR / "forecast" / "loss_blend.json").read_text())["prior"]


def storm_factor(pred, paid, trained: bool = True) -> dict:
    """Storm dollar factor. `trained`: predictions come from the trained payment model;
    other estimates share the spread between storms but not its average level."""
    pred = np.asarray(pred, float)
    paid = np.asarray(paid, float)
    ok = np.isfinite(pred) & np.isfinite(paid) & (pred >= 0) & (paid >= 0)
    pred, paid = pred[ok], paid[ok]
    n = int(len(pred))
    if n < MIN_CLAIMS or pred.sum() <= 0:
        return {"ok": False, "n": n, "reason": f"need at least {MIN_CLAIMS} settled claims with a prediction"}
    pr = _prior(); mean = pr["mean"] if trained else 0.0
    w = pr["sd"] ** 2 / (pr["sd"] ** 2 + pr["claim_cv"] ** 2 / n)
    raw = max(float(paid.sum()), 1.0) / float(pred.sum())
    lf = w * np.log(raw) + (1 - w) * mean
    half = pr["widen"] * 1.2816 / np.sqrt(1 / pr["sd"] ** 2 + n / pr["claim_cv"] ** 2)
    return {"ok": True, "n": n, "factor": round(float(np.exp(lf)), 4), "range80": [round(float(np.exp(lf - half)), 4), round(float(np.exp(lf + half)), 4)],
            "from_claims_alone": round(raw, 4), "weight_on_claims": round(float(w), 2),
            "predicted_total": round(float(pred.sum())), "paid_total": round(float(paid.sum())),
            "low_n": n < 100}


SCALED = ("severity_low_usd", "severity_mid_usd", "severity_high_usd", "contents_low_usd", "contents_mid_usd",
          "contents_high_usd", "total_mid_usd", "net_claim_p10_usd", "net_claim_p90_usd")


BUILDING = tuple(k for k in SCALED if not k.startswith("contents_"))


def apply_factor(rows: list, factor: float, settled) -> dict:
    """Scale every row's dollar fields by `factor` from its ORIGINAL values.

    `settled` maps property_id -> building amount paid (a plain set of ids is also
    accepted); a settled claim takes its real payment. Building estimates never go
    above the policy's coverage.

    Returns the new exposure totals. Rows keep `uncal_<field>` so a later
    calibration starts from the original again."""
    amounts = settled if isinstance(settled, dict) else {}
    low = mid = high = 0
    for r in rows:
        if r.get("severity_mid_usd") is None:
            continue
        pid = r.get("property_id")
        try:
            cap = float(r.get("coverage_amount") or 0)
        except (TypeError, ValueError):
            cap = 0.0
        for k in SCALED:
            if r.get(k) is None:
                continue
            r.setdefault(f"uncal_{k}", r[k])
            v = r[f"uncal_{k}"] * factor
            if k in BUILDING:
                if amounts.get(pid) is not None:
                    v = amounts[pid]
                elif cap > 0:
                    v = min(v, max(cap, r[f"uncal_{k}"]))
            r[k] = int(round(v))
        r["storm_factor"] = factor
        r["calibrated_from_settled_claim"] = pid in settled
        low += r["severity_low_usd"]; mid += r["severity_mid_usd"]; high += r["severity_high_usd"]
    return {"est_loss_low_usd": low, "est_loss_mid_usd": mid, "est_loss_high_usd": high}


def match_rows(rows: list, settled: list) -> tuple[list, list, dict]:
    """Pair settled payments with stored predictions by property_id, else policy_number.

    `paid_amount` is the BUILDING payment; the prediction used is the ORIGINAL
    (uncalibrated) building estimate. Returns (pred, paid, {property_id: paid})."""
    by_pid = {r.get("property_id"): r for r in rows}
    by_pol = {str(r.get("policy_number")): r for r in rows if r.get("policy_number")}
    pred, paid, ids = [], [], {}
    for s in settled:
        try:
            amt = float(str(s.get("paid_amount")).replace(",", "").replace("$", ""))
        except (TypeError, ValueError):
            continue
        r = by_pid.get(s.get("property_id")) or by_pol.get(str(s.get("policy_number")))
        if not np.isfinite(amt) or amt < 0 or not r or r.get("severity_mid_usd") is None or r["property_id"] in ids:
            continue
        # BUILDING prediction vs the building payment: contents are not calibrated.
        base = r.get("uncal_severity_mid_usd", r.get("severity_mid_usd"))
        if base is None:
            continue
        pred.append(float(base)); paid.append(amt); ids[r["property_id"]] = amt
    return pred, paid, ids
