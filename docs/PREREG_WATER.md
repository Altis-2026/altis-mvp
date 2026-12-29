# Pre-registration: learned radar water map in the live analysis

Committed before the compact model was scored on any test chip or any structure.

**Why.** An earlier LightGBM water model beat the pipeline's threshold step on Sen1Floods11
test chips (IoU 0.63 vs 0.44) but not on Bolivia (0.61 vs 0.69), used whole-chip statistics,
and could not run in Earth Engine.

**Model.** `pipeline/water_model.py`: gradient-boosted trees on VV, VH, VV-VH and their
3/7/15-pixel means and standard deviations, all computable in Earth Engine. Trained on the
252 train chips; tree count and cut-off chosen on the 89 validation chips. No whole-chip
statistics. Exported as an Earth Engine expression that must match LightGBM to 0.001.

**Test W (hand labels, scored once)**: test (90 chips) and Bolivia (15 chips, unseen country).
- W1 IoU not lower than the pipeline's guarded threshold on **both** (0.44 and 0.69).

**Test G (real houses, scored once)**: the 5,998 structures already labelled wet or dry by USGS
flood maps on the Brazos and San Jacinto (Harvey). A house is flagged when at least 10% of
its 50 m circle is modelled water that is not permanent water or steep ground.
- G1 on **both** rivers, flagged houses are flooded at least 1.2 times as often as average;
- G2 on **both**, it finds more flooded houses than the shipped detector (0 and 6).

**Decision.** W1, G1 and G2 all pass: the model gets a vote in triage. Anything less: it changes
no decision. If W1 passes alone it may be shown as a labelled second opinion.

**Already seen.** Earlier models' results on both data sets, including that every radar signal
so far found under 5% of flooded houses on the Brazos: the satellite passed after the peak,
and houses and trees hide water. A water map cannot fix that; expect low recall.
