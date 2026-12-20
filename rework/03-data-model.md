# Step 3: Star schema and incremental loading

## Star schema

```
                dim_date    dim_season   dim_model
                    \           |          /
 dim_team ---- fact_match   fact_prediction   fact_season_forecast   fact_team_rating
 (role-plays      (accumulating)  (append-only)    (daily snapshot)     (daily snapshot)
  home/away)
```

### Facts

| Fact | Grain | Update pattern |
|---|---|---|
| `fact_match` | one row per match, scheduled then played | updated in place (merge) |
| `fact_prediction` | match x `model_version` x `as_of_date` | append-only, never updated |
| `fact_season_forecast` | team x season x `as_of_date` x `model_version` (title, top-4, relegation odds, expected points) | one snapshot per day |
| `fact_team_rating` | team x `as_of_date` x `model_version` (attack, defence) | one snapshot per day |

The backtest and calibration are dbt models that join `fact_prediction` to `fact_match`. They
are not stored as extra tables.

### Dimensions
- `dim_team`, `dim_date`, `dim_season`, `dim_model` (half-life, ridge, git SHA, trained-at).
- `dim_team_alias` maps each source's club name to one `team_key` (replaces the alias dict in
  `clean.py`).
- `dim_team_season`: which clubs are in which season, including a promoted flag.

### Keys
- `match_id = hash(season, home_team_key, away_team_key)`. Each ordered pairing happens once per
  Premier League season, so the key survives rescheduling. Date is an attribute, not part of the key.
- Surrogate keys are deterministic hashes, so a rebuild reproduces identical keys.
- SCD Type 2 only where it earns its place. Club names are Type 1 plus the alias table.

## Loading rules

### Bronze
Append-only and immutable, partitioned by `source` and `ingest_date`. Stores the raw payload, a
content hash and `fetched_at`. A payload whose hash is already loaded is skipped, so re-running a
day is safe.

### Silver (PySpark to Iceberg)
1. **Incremental read.** Read only new bronze snapshots, tracked with Iceberg snapshot IDs. This
   works because bronze is append-only.
2. **Keep observations.** Every sighting goes into `match_observation` (`match_id`, `source`,
   `observed_at`, scores, status), append-only.
3. **Resolve by source precedence.** `silver_match` is merged on `match_id`: football-data beats
   FPL, and FPL `finished_provisional` counts as full time. Losing rows stay as observations, so
   source disagreements remain visible (the current code deletes them).
4. **Season-replace rule.** A football-data load is the whole truth for its seasons. Implement as
   a dynamic overwrite of that `season` partition. Iceberg's `WHEN NOT MATCHED BY SOURCE` could do
   the same but is **unverified**.
5. **Skip unchanged rows.** Compare a `row_hash` and write only on change, so `updated_at` stays
   meaningful. Handles VAR corrections and postponements.
6. **Quarantine, never drop.** Unmapped club names go to `silver_rejects` and fail a data-quality
   check. This would have caught the Coventry problem immediately.

### Gold (dbt)
- **Dimensions:** small full rebuilds.
- **`fact_match`:** incremental, merge on `match_id`, re-reading a 7-day lookback so late
  corrections land.
- **`fact_prediction`:** append-only with `full_refresh: false`, so a careless full refresh cannot
  erase the audit trail. A dbt test enforces that `as_of_date` is before kickoff (the no-hindsight
  guarantee behind the backtest).
- **Snapshot facts:** delete+insert by `as_of_date`, so re-running a day replaces it.
- **New model version:** backfills its own history under a new `model_version`; old versions stay.

### Streaming
The live poller and replayer write only state changes to `match_observation` (dedup on
`match_id` + payload hash). A `foreachBatch` merge then updates `silver_match` under the same
precedence rules. Detail comes in the streaming step.

## Caveats
- The `lite` profile uses the same dbt SQL. Incremental strategies on Iceberg tables through
  dbt-duckdb are **unverified** (go/no-go check 2).
- At about 4,000 matches this is more machinery than the data needs. The README should say so:
  the rules are what scale, not the volume.
