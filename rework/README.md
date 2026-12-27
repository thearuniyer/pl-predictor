# Rework: flagship data-engineering plan

Design notes for rebuilding `plpredict` as a lakehouse-style data-engineering project.
Steps are written one at a time and approved before the next.

| Step | File | Status |
|---|---|---|
| 1 | [Data sources](01-data-sources.md) | approved (reconstructed text) |
| 2 | [Architecture](02-architecture.md) | approved (reconstructed text) |
| 3 | [Data model and incremental loading](03-data-model.md) | approved |
| 4 | [Prediction layer](04-prediction-layer.md) | approved; promoted prior tested, no measurable gain (left off) |
| 5 | [Data quality](05-data-quality.md) | approved |
| 6 | [Repo structure and README outline](06-repo-and-readme.md) | approved |
| 7 | [Six-week build plan](07-build-plan.md) | draft |

## Unverified items collected so far
- football-data.co.uk terms of use; StatsBomb LICENSE; StatsBomb Premier League coverage.
- SeaweedFS compatibility with the Iceberg REST catalog; Polaris vs Lakekeeper choice.
- dbt-duckdb attaching the Iceberg catalog and running incremental models.
- Iceberg `WHEN NOT MATCHED BY SOURCE` in Spark.
- GitHub runner memory for the nightly full-stack run.
- dbt_expectations compatibility with the chosen dbt-duckdb version; Great Expectations memory on 8 GB.
- Bookmaker odds columns present in every football-data season file.
