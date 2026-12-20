# Step 2: Architecture

> Reconstructed from the decision notes of the planning chat. Runner specs and several
> compatibility claims below are **(unverified)** and listed as go/no-go checks.

## Constraints that shaped it
- Laptop with **8 GB RAM** (Windows, Git Bash, WSL2/Docker). The full stack cannot run at once.
- Goal: a flagship data-engineering portfolio piece that runs locally with Docker Compose, with
  streaming, dbt and a lakehouse table format covered.

## Decisions
- **Lakehouse format: Apache Iceberg** (chosen over Delta), medallion layers (bronze, silver, gold).
- **Catalog:** a REST catalog. Try Apache Polaris first, fall back to Lakekeeper.
- **Object store:** SeaweedFS (S3-compatible). **Avoid MinIO**: its repository was archived on
  25 Apr 2026. Fallbacks: Garage or S3Proxy. SeaweedFS plus Iceberg compatibility is **unverified**.
- **Batch compute:** PySpark in local mode, one container (bronze to silver, model runs,
  simulation, backtest folds, tuning grid).
- **Streaming:** Kafka (KRaft, single node) plus Spark Structured Streaming. A live FPL poller
  and a historical **replayer** feed the same topic.
- **Gold layer:** dbt. DuckDB is the default dbt and query engine (DuckDB 1.5.3 supports Iceberg
  INSERT/UPDATE/DELETE/MERGE, REST catalogs, schema evolution). Trino is an optional profile
  (dbt-trino: append, delete+insert, merge; needs a `current_timestamp(6)` macro override for
  Iceberg snapshots).
- **Orchestration:** Airflow in its lightest mode.

## Two execution profiles
- `lite`: DuckDB-native tables plus dbt. Used in CI. Same SQL as `full`.
- `full`: Iceberg on SeaweedFS via the REST catalog, Spark, Kafka.

## Memory plan (8 GB)
- Full stack is roughly 10 GB, so compose uses staged profiles (`core`, `batch`, `stream`,
  optional `trino`) that never all run at once.
- Cap WSL2 at about 5 GB in `.wslconfig`. Set `MSYS_NO_PATHCONV=1` for Git Bash.
- A **nightly full-stack end-to-end run in GitHub Actions** is the proof that it works.
  Runner specs are **unverified**.

## Go/no-go checks for the first build session
1. SeaweedFS + catalog + Iceberg reachable from both Spark and DuckDB.
2. dbt-duckdb can attach the Iceberg catalog and run incremental models.
3. Measure real memory with `docker stats`.

## Honest scale caveat
About 4,000 matches fit comfortably in pandas. Spark earns its place on the simulation, backtest
folds, the tuning grid and the StatsBomb event JSON. Say this in the README and in
"what I'd change at scale".
