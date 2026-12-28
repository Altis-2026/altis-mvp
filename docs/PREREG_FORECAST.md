# Pre-registration: storm claims forecast and per-claim payment model

Written and committed 2026-12-28, BEFORE any 2019-2025 storm forecast or any
2024-2025 claim payment was scored. Each script is run once.

## Part A. Storm claims forecast (`validation/forecast_check.py`)

**Question.** Using only weather, geography, policies in force and earlier
years' claims, how well can we forecast how many NFIP claims a storm produces,
where, and for how much? How much do the first claims improve it? Does it work
before landfall?

**Unit.** One row per county and weather episode (3-day county rain >= 50 mm, or a
cyclone of >= 34 kt within 300 km). Rows are created by weather, never by claims;
about 79% of training rows have zero claims. Counties need >= 50 policies.
**Outcome.** NFIP claims with a loss date from 3 days before to 7 days after the episode.
**Data.** OpenFEMA claims and policies, NOAA nClimGrid daily rain, HURDAT2 tracks,
NOAA tide gauges, USGS river gauges, NASADEM / WorldCover terrain. Policies in
force before 2010 are approximated by the January 2010 count (training rows only).
**Split.** Train 1997-2018. Test 2019-2025, a later period.
**Model (frozen).** `pipeline/forecast/model.py`: LightGBM, Tweedie 1.5, 31 leaves, 400
rounds, weight sqrt(policies). Features and settings were chosen on 1997-2018 with
whole storms held out. Ranges and reporting-speed constants come from out-of-fold
training storms.
**Storms scored.** Those with >= 100,000 policies in affected counties and >= 100
forecast claims: chosen by exposure and forecast, never by outcome.
**Baselines.** (1) claim rate by rain band x wind band; (2) each county's own history.
**Before landfall.** The GFS rain forecast and NHC official track forecast issued at
00 UTC the day before a cyclone first comes within 300 km of a county, as archived.
No surge or river forecast is used, so surge-driven storms should be forecast low.

| Rule | Pass if |
|---|---|
| A1 | smaller typical error than both baselines, and >= 55% of storms within 2x |
| A2 | the top 2% of rows hold >= 70% of claims and beat both baselines |
| A3 | the 80% range contains 70-90% of storms |
| A4 | with 3 days of opened claims: typical error <= 20% and >= 85% within 1.5x |
| A5 | for a book holding 5% of policies, day 3: blend beats claims-only and forecast-only |
| A6 | before landfall: >= 50% of scored cyclones within 3x and rank correlation >= 0.6 |

Reported, not gating: dollars, days 7 and 14, and a 1% book (in development the blend
did NOT beat simple scaling of claims for a book that small).

**Seen in development (1997-2018, storms held out):** typical factor 1.7x, 62% within
2x. Sandy, Katrina and Harvey were forecast far too low without early claims.
**Prior exposure to test years.** Individual Ida, Ian, Helene and similar claims were used
earlier for the loss model and conformal checks. County-storm claim counts for
2019-2025 have not been looked at.

## Part B. Per-claim payment model (`validation/claim_model_check.py`)

**Question.** Given water depth and what is known about a building, does the trained model
predict the building payment better than the shipped loss calculation?
**Train** losses 2016-2023; **test** losses 2024-2025 (never scored), both without Helene (used
before). Two scenarios: all terms known; only the limit, depth and basic building facts known.

| Rule | Pass if |
|---|---|
| B1 | lower normalised error in both scenarios, 95% CI by event below zero |
| B2 | better ranking of claims by payment in both scenarios |
| B3 | totals within 30% for >= 60% of events with >= 300 claims (limited-information scenario) |

**Limits stated in advance.** Conditional on a filed NFIP claim and on the RECORDED depth.
Satellite or gauge depth errors add to this error and are measured separately.
NFIP claims are not private-market claims.
