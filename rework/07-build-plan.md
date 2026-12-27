# Step 7: Six-week build plan

## Assumptions
- About **10 to 12 hours a week** beside a full-time job: two weeknights of 2 hours and one 6-hour
  weekend block. If you have less, keep the order and let the weeks stretch. Do not skip gates.
- Start **Monday 28 December 2026**, finish **Sunday 7 February 2027**.
- The 2026/27 season is live throughout, so the current site and its daily refresh must keep
  working. New code is built beside the old and replaces it only after the parity gate (Step 6).

## Already done (do not redo)
Daily refresh and Cloudflare deploy, walk-forward backtest, calibration, browser tests,
readability refactor, mobile redesign.

## Week 0: prep (about 2 hours)
- [ ] Install WSL2 and Docker Desktop. Cap WSL2 memory at 5 GB in `.wslconfig`.
- [ ] Work inside WSL2. Git Bash does not ship `make`.
- [ ] Tag the current `main` as `v1-legacy`, the rollback point.
- [ ] Read the football-data.co.uk terms of use (still unverified).

## Week 1: foundations and go/no-go spike (28 Dec to 3 Jan)
The riskiest unknowns come first.

- [ ] `ci.yml`: ruff, unit tests and browser tests on every push (the repo has only `refresh.yml`).
- [ ] `Makefile` with `test`, `lint`, `up`, `down`. Move `rework/` to `design/`.
- [ ] Compose `core` profile: SeaweedFS and an Iceberg REST catalog.
- [ ] Spike: Spark writes an Iceberg table, DuckDB reads it.
- [ ] Spike: dbt-duckdb runs an incremental model against that catalog, twice.
- [ ] Record peak memory from `docker stats`.
- [ ] ADR 0001 (Iceberg) and ADR 0002 (DuckDB by default).

**Gate (Sunday).** Decide and write down the outcome. Spend no more than this week on it.

| If this fails | Fall back to |
|---|---|
| Polaris | Lakekeeper |
| SeaweedFS with the catalog | Garage or S3Proxy |
| dbt-duckdb writing to Iceberg | Gold in DuckDB-native tables; Iceberg for bronze and silver only |

## Week 2: bronze and silver (4 to 10 Jan)
- [ ] Bronze: append-only, partitioned by `source` and `ingest_date`, with content hash.
- [ ] `spark/bronze_to_silver.py`: `match_observation`, source precedence, season overwrite,
      `row_hash`, `silver_rejects`.
- [ ] `dim_team_alias` replaces the alias dictionary in `clean.py`.
- [ ] Port `checks.py` to the bronze and silver contract; add one bad-data fixture per past incident.
- [ ] DuckDB version of the silver step for `lite` (see "One decision to confirm").

**Done when:** loading the same day twice changes nothing, and the "Coventry" fixture lands in
rejects and fails the run.

## Week 3: gold and the quality gate (11 to 17 Jan)
- [ ] dbt dimensions and facts from Step 3, including `fact_prediction` (append-only).
- [ ] dbt tests: keys, relationships, probability sums, season forecast sums, no hindsight.
- [ ] `dq_run_result` and the publish gate.
- [ ] Parity test: old and new `data.json` from the same input.

**Done when:** `make demo` runs the `lite` pipeline without Docker and parity passes.
**Resume checkpoint:** you can now describe a tested medallion pipeline with a star schema.

## Week 4: orchestration and prediction layer (18 to 24 Jan)
- [ ] Point `refresh.yml` at the new `lite` pipeline. First run both side by side for 3 days.
- [ ] Airflow DAG (local demo) calling the same CLI commands. Production stays on GitHub Actions.
- [ ] Elo model and the ladder table with block-bootstrap intervals.
- [ ] Bookmaker-odds benchmark (check which seasons have the columns).
- [ ] Spark backtest and tuning grid: the job that justifies Spark.

**Done when:** the live site is served by the new pipeline and each model has a measured result,
positive or negative.

## Week 5: streaming (25 to 31 Jan)
- [ ] Kafka (KRaft, one node) in the `stream` profile.
- [ ] Replayer first: it is repeatable and works on days without matches.
- [ ] Spark Structured Streaming into `match_observation`, then merge to `silver_match`.
- [ ] Live FPL poller on the same topic.
- [ ] Test: replaying a season twice gives the same tables as the batch load.

**Done when:** `make replay SEASON=2023` updates standings live within the 8 GB limit.

## Week 6: proof and presentation (1 to 7 Feb)
- [ ] `e2e-nightly.yml`: full stack, replay one season, assert counts and parity
      (runner memory unverified).
- [ ] README from the Step 6 outline, one architecture diagram, one GIF.
- [ ] Remaining ADRs, "what I'd change at scale", limitations.
- [ ] Fresh-clone test: follow your own quickstart from nothing.
- [ ] Rehearse a 2-minute and a 10-minute walkthrough.

**Done when:** a stranger can run the demo from the README alone.

## If you fall behind
Cut in this order: Trino profile, StatsBomb data, Great Expectations, Elo/Poisson ensemble,
Championship-based prior, bootstrap rating uncertainty, season-level calibration, live poller
(keep the replayer).

**Never cut:** CI, idempotent loading, the quality gate, parity before cutover, the README.

## Weekly habit (15 minutes each Sunday)
1. Tick the boxes and note actual hours.
2. Write three lines: what broke, why, what you decided. These become your interview stories.
3. If you are more than 4 hours behind, cut from the list above instead of adding late nights.

## Do not wait to apply
Apply now with the current project. Update the resume after week 3 and again after week 6.

## One decision to confirm
Steps 2 and 3 leave a gap: silver is written in PySpark, but `lite` uses DuckDB with no Spark.
This plan implements the silver rules twice and runs **the same fixtures and tests against both**.
The alternative is running local PySpark inside `lite`: one implementation, but a slower CI and
daily refresh. Decide before week 2.
