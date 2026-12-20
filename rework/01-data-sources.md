# Step 1: Data sources

> Reconstructed from the decision notes of the planning chat, so the wording differs from the
> original reply. Items marked **(unverified)** were not checked against the source's own terms.

## Decision

| Source | Role | Why |
|---|---|---|
| football-data.co.uk (season CSVs) | **Spine**: authoritative results, dates, and the base for fixtures history | Free, stable format, goes back to 1993, covers the Premier League and the Championship (`E1`) |
| FPL API `/api/fixtures/` | **Fast lane**: same-day results, live state, and the stream for the Kafka replayer/poller | football-data lags a day or more. FPL carries `team_h_score`, `team_a_score`, `finished`, `finished_provisional`, `kickoff_time`, `started` |
| FiveThirtyEight SPI archive (`spi_matches.csv`) | **Benchmark only**, 2016–2022 | Frozen in time, so it can only be a baseline, never a live feed |
| StatsBomb open data | **Optional side dataset** (event JSON) | Gives Spark a real semi-structured workload. Needs attribution and the logo when published. Premier League coverage is limited: check `competitions.json` first **(unverified)** |
| FBref | **Avoid** | Opta ended its feed in Jan 2026 and advanced stats such as xG were removed. Sports Reference terms prohibit bots and scraping without permission, tools built on scraped data, and AI use |

## Coverage plan
- Start with 10 seasons (2016/17 to 2025/26, about 3,800 matches) plus the current season.
- Backfill to about 2000/01 as a later milestone (more history for the walk-forward backtest).
- Add the Championship (`E1`) for the promoted-team prior (see Step 4).

## Rules learned the hard way
- FPL `finished` flips only after bonus points are checked (a whole gameweek stayed `False` the next day). Trust **`finished_provisional`** (full time). In-play matches have it `False` and are excluded.
- football-data is the whole truth for any season it contains, and replaces FPL-sourced rows for the same pairing.
- Club names differ per source ("Coventry" vs "Coventry City"). Resolve via an alias table and fail loudly on unmapped names.

## Licensing and publishing
- Publish **derived predictions**, not raw source files. Credit every source in the footer and README.
- football-data.co.uk terms and the StatsBomb LICENSE.pdf were **not read** **(unverified)**. Read both before publishing anything built on them.
