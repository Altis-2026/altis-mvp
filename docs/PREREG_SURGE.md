# Pre-registration: surge-aware forecast, and a clean 2026 test

Committed before any score below was computed. Each test is scored once and reported
as measured, pass or fail. Code: `validation/surge_check.py`.

## What was already seen
- 2019-2025 results of the **shipped** models (docs/PREREG_FORECAST.md). Their misses on
  Ian and Helene before landfall are the reason surge was added, so 2019-2025 is not a
  blind test for the idea. No surge **claims** model has been scored on those years.
- Physics surge heights were compared with tide gauges on 2019-2025 storms, and water
  heights (not claims) were looked at for Ian, Helene and Milton counties.
- 2026: only **national monthly** claim counts (e.g. Jun 1,782, Sep 2,262). No county or
  storm count has been looked at.
- Development (1997-2018): about ten surge variants were compared. On 7 storms from
  2015-2018 the chosen one had an rms log error of 1.56 against 1.83 for the shipped
  design. That gain is small-sample and picked from several, so it proves nothing alone.

## Models, fixed now
- **Shipped**: weather features (rain, track, exposure, history).
- **Surge**: the same plus the 7 features in `pipeline/forecast/surge.py`, trained on
  physics surge from observed tracks, same LightGBM settings; surge features may only
  raise the forecast. Before landfall its input is the NHC P-Surge 10% height + 0.45 m
  when published within 12 h of the issue time, otherwise physics on the NHC track.

## Test S: before landfall, storms of 2019-2025
Both trained on 1997-2018. Same storms, issue times and scoring filter as the published
test (policies >= 100,000 and shipped forecast >= 100 claims). Error = |log(actual/forecast)|.
Surge replaces the shipped model only if **all** hold:
1. S1 rms log error at least 5% lower;
2. S2 share within 3x not lower;
3. S3 with perfect weather (observed rain and track), typical factor on 2019-2025
   tropical storms no more than 2% worse.

## Test N: 2026, never used for anything
Shipped model exactly as committed at `0e9f87b0` (trained 1997-2025). County episodes
starting 1 Jan - 15 Oct 2026, observed rain (nClimGrid) and NHC working tracks, FEMA claims
file downloaded in Nov 2026. A few late claims will be missing. Same scoring filter.
1. N1 typical factor beats both the rain x wind table and county history;
2. N2 at least 55% of storms within 2x;
3. N3 the 80% range holds 70-90% of storms.
The surge model (trained 1997-2025) is scored beside it for information: 2026 had few
landfalls, so it cannot settle the surge question. Before-landfall forecasts for 2026
named storms are listed, not scored, unless five or more pass the filter.

---
# Results (2026-12-29; `outputs/forecast/surge_check.json`)

**Deviation, disclosed.** The rules say surge features may only raise the forecast. The first
scoring run did not apply that limit (a coding slip), so it tested a model that was not the
registered one. The slip was fixed and the test run again. Both runs pass every rule. The
registered version, below, decides; the first is kept in `surge_check_first_run.json`
(S: rms 1.300, typical 2.67x, within 3x 61%). The shipped model's scores are the same in both.

**Test S, before landfall, 18 storms of 2019-2025: all three rules passed. Surge adopted.**

| | shipped | with surge |
|---|---|---|
| rms log error (S1) | 1.488 | **1.321** (11% lower) |
| within 3x (S2) | 61% | **67%** |
| typical factor, perfect weather, 30 tropical storms (S3) | 2.02x | **1.94x** |
| typical factor before landfall (no rule) | **1.80x** | 2.43x |
| within 2x before landfall (no rule) | **56%** | 44% |

The worst misses shrank: Ian 2,931 -> 9,421 (actual 48,804), Helene 4,184 -> 20,642
(57,613). The price is overshoot on moderate storms: Dorian 2,519 -> 9,096 (1,501), Delta
2,405 -> 5,357 (2,159). The median storm got worse, which the rules did not cover, so the
app shows both numbers. Ian and Helene are still far too low.

**Test N, 2026, shipped model: all three rules passed.**

| 14 storms, 1 Jan - 15 Oct 2026 | shipped | surge | rain x wind table | county history |
|---|---|---|---|---|
| typical factor (N1) | **1.75x** | 1.88x | 2.10x | 6.17x |
| within 2x (N2) | 57% | 57% | 50% | 21% |
| rms log error | 0.79 | 0.80 | 1.21 | 2.00 |

80% range held 71% of storms (N3). All forecasts together were 0.98 of actual claims.
Limits: 14 storms is few, so 57% has a wide margin; 2026 was quiet; the top 2% of county
rows held only 38% of claims (84% in 2019-2025). These use observed weather. Before
landfall only Isaias could be scored: 815 shipped, 1,517 with surge, 448 actual.
