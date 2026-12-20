# Step 5: Data quality

## Tool choice
**dbt tests are the main gate. Great Expectations is optional, not a second copy of the same checks.**

| | dbt tests | Great Expectations |
|---|---|---|
| Runs on | tables in the warehouse (SQL), so gold and silver | DataFrames and files, so raw batches before load |
| Cost here | none: dbt is already in the stack, runs in `lite` CI in seconds | extra dependency and memory on an 8 GB machine **(unverified)** |
| Strength | not_null, unique, relationships, accepted_values, singular SQL for business rules, `store_failures` | rich expectation suites, generated data docs |

Plan: dbt tests for silver and gold. The existing Python checks become the bronze to silver
contract (they already run before anything is published). Great Expectations is a stretch
goal for the bronze layer in the last build weeks, only if time allows.
`dbt_expectations` (range and distribution tests) compatibility with the chosen dbt-duckdb
version is **unverified**.

## What gets checked, by layer

| Layer | Checks | On failure |
|---|---|---|
| Bronze (per file or API batch) | expected columns present; row count above a floor; content hash not seen before; fetch time recorded; payload parses | reject the batch, keep the old data |
| Silver (row contract) | result matches score; no negative or implausible goals; date inside the season window (1 Aug to 31 Jul); club names resolved via `dim_team_alias`; no duplicate `match_id` | bad rows to `silver_rejects` and fail the run |
| Cross-source | football-data and FPL scores agree where both report a match | warn, and keep both observations |
| Gold (dbt) | `match_id` unique and not null; foreign keys to every dimension; `result` in H/D/A; a finished season has 20 clubs and 380 matches | fail, do not publish |
| Predictions | probabilities in [0,1] and sum to 1; `as_of_date` before kickoff (no hindsight) | fail, do not publish |
| Season forecast | per snapshot: title probabilities sum to 1, top-4 sum to 4, relegation sum to 3, expected points consistent with games played | fail, do not publish |
| Freshness and volume | latest finished match is not stale; row count did not drop more than a set percentage versus the last run | warn |
| Streaming | duplicate payload hash dropped; scores that go backwards flagged; a match "in play" for over about 3 hours flagged | warn |

The season-forecast sums are the strongest invariants in the project: they are exact, cheap, and
catch whole classes of simulation bugs.

## Severity and the publish gate
- **error**: pipeline stops and gold is not updated. The site keeps showing the last good data.
- **warn**: publish, and record the warning.
- Every check writes one row to `dq_run_result` (run id, layer, check, severity, failed rows,
  timestamp). dbt's `store_failures` keeps the failing rows themselves.
- The site footer can show a "data health" line from that table (for example "all checks passed
  at 2026-12-20 11:24 UTC"). This is visible proof the quality work exists.

## Tests for the tests
Every real bug becomes a check **and** a fixture, so it cannot come back:
- the Coventry / Coventry City name mismatch (21 clubs)
- FPL `finished` vs `finished_provisional`
- an early-season gap that made the completeness check fire wrongly
- a duplicated fixture
- a score disagreement between the two sources
Fixtures are tiny hand-written data files in `quality/fixtures/`. A test feeds each one in and
asserts the right check fails.

## Layout
```
dbt/models/**/schema.yml      generic tests and thresholds
dbt/tests/*.sql               singular business-rule tests
quality/contracts.py          bronze and silver contract checks (the current checks.py, ported)
quality/fixtures/             one bad-data file per past incident
tests/test_quality.py         each fixture must trip its check
```

## Caveats
- At about 4,000 matches the checks run in seconds, so the effort is about the habit and the gate,
  not performance. Say that in the README.
- Anomaly detection on ratings (drift between refits) is a nice-to-have, not part of the gate.
