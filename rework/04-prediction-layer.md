# Step 4: Prediction layer (Elo, Poisson, backtest, calibration)

## The model ladder
Every model must earn its place in the backtest. A model that does not beat the one below it is
kept as a documented negative result, not shipped.

| # | Model | Outputs | Role |
|---|---|---|---|
| 0 | Baselines: climatology (home/draw/away frequencies), archived 538 SPI (2016-22), optionally bookmaker-implied odds from the football-data columns (**check availability per season**) | W/D/L | The yardsticks. Odds are a benchmark only, never a feature |
| 1 | **Elo** | W/D/L | Simple, incremental (one state update per match), fits the streaming path |
| 2 | **Poisson** attack/defence, then **Dixon-Coles** (home advantage, low-score `rho`, time decay, ridge) | W/D/L, expected goals, full scoreline matrix | **Production model.** The scoreline matrix is needed for season simulation and goal-difference tie-breaks |
| 3 | Promoted-team prior (hierarchical shrinkage, then Championship-based) | same as 2 | Fixes the early-season weakness of promoted clubs |
| 4 | Ensemble of 1 and 2 (linear pool, weight tuned walk-forward) | W/D/L | Kept only if it wins |

### Elo details
- Start at 1500. Parameters: home advantage (rating points), `K`, a margin-of-victory multiplier,
  and between-season regression toward the mean. All tuned on the walk-forward harness.
- Elo gives an expected score, not a draw probability. Convert with an **ordered logit**:
  `p_home = sigmoid((d - c)/s)`, `p_away = sigmoid((-d - c)/s)`, `p_draw = 1 - p_home - p_away`,
  where `d` is the rating difference plus home advantage and `c`, `s` are fitted.
- Elo cannot drive the season simulation on its own (no scorelines), which is why it is a
  baseline and ensemble member, not the production model.

### Poisson to Dixon-Coles ablation
Show the steps separately in the README so every component has a measured effect:
independent Poisson, then + home advantage, + time decay, + `rho`, + ridge.

### Promoted-team prior (the critic's point)
Today a club with zero games gets the 25th-percentile rating, but after a game or two the ridge
pulls it toward the **league average**. The two rules disagree. Replace with one rule:
1. Shrink promoted clubs toward the **promoted-team mean**, estimated from past promoted clubs'
   first-season ratings, not toward the league mean.
2. Later: add a Championship (`E1`) rating, translated by a single league-strength offset learned
   from past promoted clubs (only about 3 clubs per season, so one parameter plus shrinkage).
3. Judge it on the "promoted clubs" and "first 8 matchweeks" slices below, not just overall.

### Uncertainty in the season simulation
Ratings are currently treated as exact when simulating the rest of the season, which makes odds
for thinly observed clubs too extreme. Draw ratings from a bootstrap of refits (for example 50
refits x 200 simulated seasons each) so uncertain clubs get wider position distributions.

## Step 4a: promoted-club prior (built, awaiting a real-data run)
- `model.fit(..., promoted=..., promoted_prior=(attack, defence))`: promoted clubs are pulled
  toward the typical first-season rating of past promoted clubs instead of toward the league
  average, and a club with no games yet starts exactly at that prior. One rule replaces the old
  two.
- The prior is the average end-of-season rating of clubs promoted in **earlier** seasons only
  (`first_season_ratings`, `promoted_prior_for`). With fewer than 6 past promoted clubs it falls
  back to the old rule.
- `plpredict compare-priors --seasons 2018-2025` scores old rule vs new rule on the same matches
  (all matches, first 120 of each season, matches involving a promoted club, and so on) with
  paired block-bootstrap intervals.
- Default behavior is unchanged until the real-data result is in.

## Evaluation protocol
- **Walk-forward:** refit every 28 days on strictly earlier matches. Store every prediction in
  `fact_prediction` with its `as_of_date`.
- **No-leakage test:** changing any result *after* `as_of` must not change that prediction.
- **Metrics:** RPS (primary, because outcomes are ordered), Brier, log loss.
- **Significance:** paired comparison on the same matches with a block bootstrap by matchweek.
  Differences of about 0.001 RPS over a few thousand matches are noise. Say so, and only claim a
  win when the interval excludes zero.
- **Slices:** first 8 matchweeks; matches involving promoted clubs; by season; by outcome.
- **Tuning discipline:** the existing `plpredict tune` already ranks settings on tune seasons
  and scores separate holdout seasons it never ranks on. Keep that rule for every new model and
  report the holdout numbers.
- **Expectation:** a goals-only model will most likely trail closing bookmaker odds. Report the
  gap rather than claiming to beat anyone.

## Calibration
- **Match level:** reliability diagram per outcome, ECE with bootstrap intervals. Compare models
  on the **same matches** (the current ECE figures use different sample sizes, so they are not
  directly comparable).
- **Recalibration** only if needed: temperature scaling fitted walk-forward on earlier folds,
  never in-sample. Isotonic needs more data than we have.
- **Season level (the real test of the critic's concern):** backfill forecast snapshots at
  matchweeks 5, 10, 15, ... for every historical season. Check whether clubs given 10-20% for the
  top four finished there about 10-20% of the time, and score final-position distributions with
  RPS. This runs as a Spark job (seasons x snapshots x model versions x parameters).

## Code layout
```
plpredict/models/    base.py (fit(matches_before, as_of) -> FittedModel; predict(fixtures)),
                     elo.py, poisson.py, dixon_coles.py, ensemble.py
plpredict/evaluation/ walkforward.py, metrics.py, calibration.py, slices.py
```
Each model registers a row in `dim_model` and writes `fact_prediction`.

## Acceptance criteria
- Every model beats climatology on the test seasons.
- Each added component shows a measured, interval-backed effect, or it is reported as negative.
- The promoted-team prior improves the promoted-club and early-season slices without hurting
  overall RPS.
- Season-level calibration is published next to match-level calibration.
