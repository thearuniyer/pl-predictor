# Step 6: Repo structure and README outline

## Principles
- **Same repo, strangler migration.** `docs/` is the generated site that Cloudflare serves, and the
  daily refresh must keep working throughout. The new stack is built beside the current one and
  only replaces it once it produces the same `data.json` (see "Parity gate").
- **`docs/` stays the site output.** Design notes live in `design/` (this `rework/` folder moves
  there), so nothing is confused with the generated site.
- **One command per job.** A `Makefile` is the interface: `make demo`, `make up`, `make test`.

## Layout
```
pl-predictor/
  README.md
  Makefile                 demo | up | down | test | lint | replay | dbt | e2e
  docker-compose.yml       profiles: core, batch, stream, trino (never all at once on 8 GB)
  .env.example
  infra/                   per-service config: spark image, kafka, seaweedfs, catalog, airflow
  src/plpredict/           the Python package
    ingest/  quality/  models/  evaluation/  simulate/  streaming/  cli.py
  spark/                   jobs: bronze_to_silver.py, simulate.py, backtest_grid.py, stream_ingest.py
  dbt/                     models/, tests/, macros/, profiles.yml (lite = duckdb, full = trino)
  airflow/dags/            thin DAGs that call the same CLI commands
  site/                    static front-end source (today: src/plpredict/static)
  docs/                    GENERATED site output served by Cloudflare. Do not hand-edit
  design/                  these notes + adr/0001-iceberg.md, 0002-duckdb-default.md, ...
  tests/                   unit/, integration/, quality/fixtures/
  .github/workflows/       ci.yml, refresh.yml, e2e-nightly.yml
```

## CI plan
| Workflow | Trigger | Does | Target time |
|---|---|---|---|
| `ci.yml` | every PR and push | ruff, unit tests, browser tests, `lite` pipeline on a small fixture, dbt tests | under 5 min |
| `refresh.yml` | daily 06:00 UTC and manual | refresh, quality gate, rebuild site, commit `docs/` | as today |
| `e2e-nightly.yml` | nightly | full stack in Docker, replay one season end to end, assert row counts and parity | best effort. Runner memory **unverified** |

## Parity gate (the cutover rule)
The new pipeline must reproduce the current site's numbers on the same input: match counts equal,
standings equal, forecast probabilities within a stated tolerance (same seed). A test compares the
two `data.json` files. Until it passes, the current pipeline stays in charge.

## README outline
1. **Pitch**: two sentences, live link, one screenshot or GIF.
2. **Quickstart**: `make demo` (lite, a couple of minutes, no Docker) and `make up` (full stack).
3. **Architecture**: one diagram, then one short paragraph per layer.
4. **Data sources and licensing**: what is used, what is avoided (FBref) and why.
5. **Data model**: the star schema diagram and grain of each fact.
6. **Incremental loading and idempotency**: the six silver rules, in plain words.
7. **Modeling**: the model ladder, the backtest table with intervals, calibration plots, and the
   negative results (promoted-club prior: no measurable gain).
8. **Data quality**: checks by layer and the publish gate.
9. **Streaming demo**: `make replay SEASON=2023` and what to watch.
10. **Testing and CI**: what runs when.
11. **Decisions and trade-offs**: index of the ADRs.
12. **What I'd change at scale** (below).
13. **Limitations**: goals-only model, likely trails bookmaker odds, no claim of beating anyone.
14. **Repo map, credits and licenses.**

## What I'd change at scale
About 4,000 matches fit in pandas. This stack is built to show the patterns, not because the
volume needs it. With real volume (many leagues, event-level data, many users):

- **Compute:** Spark moves from one local container to a cluster (EMR or Kubernetes) with
  autoscaling. Partition by season and league. The simulation and backtest grid are the first jobs
  that need it.
- **Table maintenance:** Iceberg compaction (`rewrite_data_files`), snapshot expiry and orphan
  file cleanup become scheduled jobs. At this size small files are not a problem.
- **Storage and catalog:** SeaweedFS becomes S3. The REST catalog becomes a managed one (Glue,
  Polaris or Nessie) with role-based access per layer.
- **Ingestion:** the poller feeds managed Kafka partitioned by `match_id`, with a schema registry
  and compatibility rules, a dead-letter topic and idempotent merges so retries are safe.
- **Orchestration:** a managed scheduler (MWAA or Astronomer), or Dagster for asset-level lineage;
  partition-aware backfills, retries and SLAs.
- **Transformations:** dbt runs on Trino, Spark or a warehouse instead of DuckDB; slim CI with
  `state:modified` and deferral so a pull request only builds what it changed.
- **Model lifecycle:** a model registry and champion/challenger comparison on top of
  `model_version`; features computed once and shared.
- **Observability:** lineage (OpenLineage), metrics and alerts for freshness, volume and quality
  failures sent to chat, and cost tracking.
- **Contracts and security:** data contracts with each producer, secrets in a manager, least-
  privilege roles. No personal data here, but the habits are the same as in regulated work.

**What would not change:** the star schema and its grain, the idempotency rules, the data quality
gate and the walk-forward evaluation discipline. Those are the parts that scale.
