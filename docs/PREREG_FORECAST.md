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

---

# Results (each script run once, 2026-12-28, after the commit above)

Full numbers: `outputs/forecast/forecast_check.json`, `outputs/forecast/claim_payment_check.json`.

## Part A: all six rules met

| Rule | Result |
|---|---|
| A1 | PASS. 138 storms: typical factor 1.51x, 67% within 2x (rain/wind table 3.06x, 38%; county history 5.4x, 25%) |
| A2 | PASS. Top 2% of rows hold 84.5% of claims (table 72.5%, history 14.1%) |
| A3 | PASS. The 80% range held 80.4% of storms |
| A4 | PASS. Day 3: typical error 9%, 97% within 1.5x |
| A5 | PASS, narrowly. 5% book, day 3: blend 1.199x, claims only 1.229x, forecast only 1.912x |
| A6 | PASS, narrowly. 18 scored cyclones: 61% within 3x, rank correlation 0.66 |

**Read these with the passes.**
- The headline is carried by ordinary heavy-rain storms. The 30 tropical storms alone: 43% within 2x, typical factor 2.3x.
- The worst storms are the worst misses. After the storm: Helene 57,613 actual vs 10,261; Ian 48,804 vs 18,511; Ida 27,895 vs 66,900.
- Before landfall: Ian 48,804 vs 2,931; Helene 57,613 vs 4,184. There is no surge forecast in the inputs.
  For 27 of all 50 cyclones there was no forecast at that time: NHC had not yet issued an official track.
  Five more fell below the 100-claim or 100,000-policy threshold.
- Most of the day-3 accuracy comes from the claims, not the weather model (claims only: 10% typical error).
  For a 1% book, simple scaling of claims was slightly better at every horizon.
- Dollars: typical factor 2.0x, 49% within 2x; the 80% range held 79%.
- The test used final NOAA tracks and rain. Live runs use preliminary versions, which were not tested separately.

## Part B: all three rules met

37,527 claims. Normalised error, new vs shipped: 0.848 vs 1.032 (all terms known), 0.908 vs 0.939 (limited
information). Rank correlation 0.50 vs 0.34, and 0.44 vs 0.30. B3: 8 of 12 events within 30%.

**Read these with the passes.** Pooled totals ran 33% high in both scenarios. With limited information the OLD method had
the better total (+10%). Beryl was worse with the new model in that scenario (1.24 vs 1.15).
Exploratory follow-up (`claim_payment_calibration.json`): scaling by settled claims cuts the typical error of an event
total from 22% to 11% after 50 claims and 6% after 200, with claims drawn at random.

## What ships
- `outputs/forecast/weather*`: weather-only claims model refitted on 1997-2025. Used live.
- `outputs/forecast/replays.json`: past storms from the locked-test model (1997-2018), checked to reproduce this test.
- `outputs/forecast/claim_payment.txt`: payment model refitted on 2016-2025 (281,760 claims).
- The after-storm model that also uses tide and river gauges is NOT served live; it appears in replays only.
Refitted models cannot be scored on the storms they now include. The next honest test is the 2026 season onward.
