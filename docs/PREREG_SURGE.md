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
