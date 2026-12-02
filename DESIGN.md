# Technical Design Document — `plpredict`

> **How to read this document:** Every section pairs a plain-English explanation (accessible if you are newer to software or statistics) with the exact engineering and mathematical details (for experienced engineers). Together, it serves as a complete map of every file, table, equation, and UI metric in `plpredict`.

---

## 1. Big Picture: What `plpredict` Does

`plpredict` predicts English Premier League football matches and final league tables.
In plain terms, it does four things in order:
1. **Collects** historical match results (from `football-data.co.uk`) and archived FiveThirtyEight forecasts (`spi_matches.csv`).
2. **Cleans & checks** the data so team names match across sources and corrupted rows never sneak into the model.
3. **Learns team strengths** (how good each club is at attacking and defending) using a statistical model called **Dixon-Coles**, then simulates the rest of the season **10,000 times** to estimate title, top-4, and relegation odds.
4. **Publishes** an interactive static website in `docs/` (hosted on GitHub Pages) and scores its own past predictions against real outcomes.

---

## 2. System Architecture & Data Flow

`plpredict` is built as an offline-reproducible batch pipeline backed by local raw file caching and DuckDB:

```mermaid
flowchart LR
    FD["football-data.co.uk (E0 CSVs)"] --> RAW["Bronze: data/raw/ (untouched CSV cache)"]
    SPI["538 SPI Archive (spi_matches.csv)"] --> RAW
    RAW -->|"clean.py (canonical names, dates)"| DB["Silver: data/plpredict.duckdb (matches, spi_pl)"]
    DB -->|"checks.py (4 quality gates)"| GATE{"All checks pass?"}
    GATE -->|"No"| FAIL["Exit non-zero"]
    GATE -->|"Yes"| MODEL["model.py (Dixon-Coles fit)"]
    MODEL --> SIM["simulate.py (10,000x Monte Carlo)"]
    MODEL --> BT["backtest.py (28-day walk-forward)"]
    SIM --> DASH["dashboard.py -> docs/data.json"]
    BT --> DASH
    DASH --> SITE["Static Site (docs/index.html)"]
```

### Why This Architecture?
- **Bronze layer (`data/raw/`)**: Raw downloads are saved untouched on disk. Once downloaded, every downstream step (cleaning, checking, fitting, simulating, backtesting, and dashboard generation) runs **100% offline** and deterministically.
- **Silver layer (`data/plpredict.duckdb`)**: Cleaned, normalized tables live in a single embedded analytical database ([DuckDB](https://duckdb.org/)). No database server is required.
- **Static Output (`docs/`)**: Instead of running a live Python backend server, `dashboard.py` pre-computes `docs/data.json` and copies static HTML/CSS/JS files into `docs/`, which GitHub Pages serves directly for free.

---

## 3. Data Storage: Where Everything Lives & Exact Schemas

### File System Layout
| Path | Layer / Role | Tracked in Git? |
| :--- | :--- | :--- |
| `data/raw/footballdata_E0_XXYY.csv` | **Bronze** — Raw season CSVs from `football-data.co.uk` (e.g., `2627` = 2026/27). | No (`.gitignore`) |
| `data/raw/spi_matches.csv` | **Bronze** — Archived FiveThirtyEight global club SPI CSV. | No (`.gitignore`) |
| `data/plpredict.duckdb` | **Silver** — DuckDB database holding `matches` and `spi_pl`. | No (`.gitignore`) |
| `src/plpredict/` | Core Python package (pipeline, model, CLI, static assets). | Yes |
| `tests/` | `pytest` unit and synthetic-league test suite. | Yes |
| `docs/` | Generated static website (`index.html`, `styles.css`, `app.js`, `data.json`). | Yes |
| `.github/workflows/refresh.yml` | CI/CD workflow for linting, testing, data refresh, and Pages updates. | Yes |

### DuckDB Tables (`data/plpredict.duckdb`)

#### 1. `matches` (Silver — Primary Results Table)
Created in `src/plpredict/storage.py`:
```sql
CREATE TABLE IF NOT EXISTS matches (
    date DATE NOT NULL,
    season INTEGER NOT NULL,       -- start year, e.g. 2026 for 2026/27
    home_team VARCHAR NOT NULL,    -- canonical club name
    away_team VARCHAR NOT NULL,    -- canonical club name
    home_goals INTEGER NOT NULL,
    away_goals INTEGER NOT NULL,
    result VARCHAR NOT NULL,       -- 'H' (home win), 'D' (draw), or 'A' (away win)
    PRIMARY KEY (date, home_team, away_team)
);
```
- **Idempotency**: `upsert_matches()` uses `INSERT INTO matches ... ON CONFLICT (date, home_team, away_team) DO UPDATE SET ...`. Re-running `plpredict refresh` never creates duplicate rows, and if a source CSV corrects a score later, the existing row is updated in place.

#### 2. `spi_pl` (Silver — Benchmark Table, Optional)
Created via `replace_table(con, "spi_pl", spi)` (`CREATE OR REPLACE TABLE spi_pl AS SELECT * FROM incoming`).
Holds Premier League rows (`2016`–`2022`, 380 matches/season = 2,660 rows) extracted from `spi_matches.csv`:
- Key columns: `date`, `season`, `home_team`, `away_team`, `spi1`, `spi2`, `prob1`, `prob2`, `probtie`, `proj_score1`, `proj_score2`, `score1`, `score2`, `xg1`, `xg2`, `nsxg1`, `nsxg2`.
- Used solely as an external historical benchmark in `backtest.py` and `dashboard.py`.

#### 3. `fixtures` (Silver — Upcoming Schedule Table, Optional)
Created via `replace_table(con, "fixtures", fixtures)` from the public Fantasy Premier League API (`bootstrap-static` + `fixtures`, cached in `data/raw/fpl_*.json`):
- Columns: `season`, `matchweek`, `kickoff_utc`, `date`, `home_team`, `away_team`.
- Joined into `docs/data.json` by `dashboard.py` so Remaining Matches show matchweeks and kickoff dates when available (and gracefully skipped if offline).

#### 3. `docs/data.json` (Gold — Pre-Computed Dashboard Payload)
Generated by `build_dashboard_data()` and read by `docs/app.js`:
- `meta`: Season label, generation timestamp, last match date, matches played/remaining, simulation count, and fitted global parameters (`home_adv`, `rho`, `half_life_days`).
- `standings`: Array of 20 club objects combining current real-world table stats (`mp`, `w`, `d`, `l`, `gf`, `ga`, `gd`, `pts`), model ratings (`attack`, `defence`, `rating`), and Monte Carlo forecasts (`exp_points`, `exp_position`, `p_title`, `p_top4`, `p_relegation`).
- `fixtures`: All remaining unplayed `(home, away)` pairings for the season with `xg_home`, `xg_away`, `p_home`, `p_draw`, and `p_away`.
- `backtest`: Per-season Brier, RPS, and Log Loss comparing `plpredict model`, `climatology baseline`, and `538 SPI (archived)`.
- `calibration`: 10-bin reliability curve data and Expected Calibration Error (`ece`) for `plpredict` and `538 SPI`.
- `track_record`: Current season's match-by-match out-of-sample walk-forward predictions scored against actual results (`summary` + `matches`).

---

## 4. Module-by-Module Codebase Guide

### `src/plpredict/config.py` — Central Configuration
- Defines canonical paths (`ROOT`, `DATA_DIR`, `RAW_DIR`, `DB_PATH`).
- Defines source URLs:
  - `FOOTBALL_DATA_URL`: `https://www.football-data.co.uk/mmz4281/{code}/E0.csv` (`E0` = Premier League).
  - `SPI_ARCHIVE_URLS`: Ordered list of mirrors (FiveThirtyEight, DataHub, Wayback Machine) if `data/raw/spi_matches.csv` is not already cached locally.
- `season_code(start_year)`: Converts `2025` → `'2526'` for `football-data.co.uk` URLs and filenames.

### `src/plpredict/ingest.py` — Resilient Downloading & Bronze Caching
- `fetch_bytes(url, retries=3, backoff=2.0, timeout=30)`: HTTP GET with exponential backoff (`2s`, `4s`, `8s`). Immediately stops retrying on `4xx` client errors (except `429 Too Many Requests`), because retrying a `404` will never succeed.
- `cached_download(url, dest, refresh=False)`: Returns the local file in `data/raw/` if it exists and `refresh=False`; otherwise downloads and saves it.
- `load_footballdata_season(start_year, refresh=False)`: Downloads/reads `footballdata_E0_{code}.csv` and decodes with `latin-1` (older CSVs contain stray non-UTF-8 bytes).
- `load_spi_archive(refresh=False)`: Reads `data/raw/spi_matches.csv` if present, or tries each mirror in `SPI_ARCHIVE_URLS` in order.

### `src/plpredict/clean.py` — Normalization & Schema Alignment
- `CANONICAL_ALIASES` & `canonical_team(name)`: Maps variant spellings (`"Man United"`, `"Nott'm Forest"`, `"Wolves"`, `"Brighton"`, etc.) to one canonical name so tables join cleanly.
- `parse_footballdata_dates(dates)`: Explicitly parses `%d/%m/%Y` first and falls back to `%d/%m/%y` for older files. *(Why: pandas' automatic date inference can silently swap day and month on ambiguous dates like `04/08/2024`.)*
- `clean_footballdata(raw, season)`: Validates required columns (`Date`, `HomeTeam`, `AwayTeam`, `FTHG`, `FTAG`, `FTR`), drops unplayed fixtures (rows missing full-time scores), normalizes team names, and sorts by `(date, home_team)`.
- `clean_spi(raw, known_teams=None)`: Handles **both** published 538 CSV layouts:
  1. Files with `league` and `season` columns (filters `league == "Barclays Premier League"`).
  2. Files with only a numeric `league_id` (uses `_find_premier_league_id()` to pick the league containing at least 4 of 6 `PL_SENTINEL_CLUBS` and at most 24 teams per season, excluding 32+ team European competitions; derives `season` from August onward).
  Tracks any unmatched team names in `out.attrs["unmapped_teams"]` so join gaps are never silent.

### `src/plpredict/storage.py` — DuckDB Persistence
- `connect(path=None)`: Opens DuckDB (or `:memory:` in tests), creates parent directories, and ensures the `matches` table exists.
- `upsert_matches(con, df)`: Idempotent primary-key upsert into `matches`.
- `load_matches(con)`: Returns the full `matches` table sorted by `date, home_team`.
- `load_table_if_exists(con, name)` & `replace_table(con, name, df)`: Safely reads optional tables like `spi_pl` or replaces them atomically.

### `src/plpredict/checks.py` — Data-Quality Gates
Runs four SQL checks via `run_all(con)`. If any `CheckResult.ok` is `False`, `plpredict check` / `plpredict refresh` exits with code `1` (blocking CI):
1. `check_result_matches_score`: Ensures `result` (`H`/`D`/`A`) matches `home_goals` vs `away_goals`.
2. `check_impossible_values`: Flags negative goals, `> 15` goals, or `home_team = away_team`.
3. `check_season_completeness`: Flags seasons that don't have `20` distinct home teams or exceed `380` matches.
4. `check_duplicate_fixtures`: Flags the same `(season, home_team, away_team)` appearing more than once (which usually indicates a team-name alias bug).

### `src/plpredict/model.py` — Dixon-Coles Match Model
- `DixonColes`: Dataclass storing `attack`, `defence`, `home_adv`, `rho`, `half_life_days`, `n_matches`, `default_attack`, and `default_defence`.
  - `expected_goals(home, away)` computes $(\lambda, \mu)$.
  - `score_matrix(home, away, max_goals=10)` builds the $11 \times 11$ score probability matrix with the Dixon-Coles low-score correction and normalizes it to sum to `1.0`.
  - `outcome_probs(home, away)` sums the lower triangle (Home Win), diagonal (Draw), and upper triangle (Away Win) via `outcome_from_matrix()`.
- `fit(matches, as_of=None, half_life_days=365.0, ridge=1.0)`: Fits parameters via `scipy.optimize.minimize(..., method="L-BFGS-B")` on matches strictly before `as_of`.

### `src/plpredict/simulate.py` — Monte Carlo Season Simulator
- `_seed_played_matches(...)`: Applies actual results from `played` to all `n_sims` simulation rows.
- `simulate_season(model, played, teams, n_sims=10_000, seed=0)`: Samples every remaining `(home, away)` fixture from `model.score_matrix(home, away)` via inverse-CDF (`np.searchsorted`), ranks clubs by **Points → Goal Difference → Goals For** (+ tiny random tie-break noise), and returns `exp_points`, `exp_position`, `p_title`, `p_top4`, and `p_relegation`.

### `src/plpredict/backtest.py` — Walk-Forward Backtest, Tuning & Calibration
- `walk_forward(matches, season, refit_days=28, ...)`: Steps through `season` in 28-day blocks, refitting only on matches strictly before each block start (requiring `min_train_matches=380`).
- `baseline_probs(matches, before)`: Computes historical league-wide H/D/A frequencies before `before` (climatology baseline).
- `score(preds, p_cols)`: Computes `brier`, `rps`, and `log_loss`.
- `compare(preds, matches, spi=None)`: Scores the model, climatology, and (when overlapping on `(season, home_team, away_team)`) archived 538 SPI on the exact same set of matches.
- `calibration_bins(preds, p_cols, n_bins=10)`: Flattens H/D/A probabilities into `n_bins` buckets and computes Expected Calibration Error (`ece`) and per-bin `mean_pred` vs `obs_freq`.
- `early_season_mask(preds, n_matches=120)`: Marks the first `n_matches` (~12 matchweeks) of each season where small samples and promoted teams cause the largest overconfidence.
- `tune(matches, tune_seasons, holdout_seasons, ridges, half_lives, ...)`: Grid-searches `(ridge, half_life_days)` pairs ranked by `tune_rps`, while separately reporting `holdout_*` and `early_*` RPS and Log Loss (plus a climatology reference row) so hyperparameter overfitting is immediately visible.

### `src/plpredict/dashboard.py` & `src/plpredict/static/` — Static Site Generator
- `build_dashboard_data(con, season, ...)`: Orchestrates model fitting, season simulation, current standings, remaining fixtures, multi-season backtest comparison, calibration curves, and current-season track record into one JSON-serializable dict.
- `render_dashboard(data, out_dir="docs")`: Copies `index.html`, `styles.css`, and `app.js` from `src/plpredict/static/` and writes `data.json` into `docs/`.
- `static/index.html`, `static/styles.css`, `static/app.js`: Vanilla HTML/CSS/JS frontend styled after FiveThirtyEight's editorial layout (tabular numerals, coral/blue/gold probability heatmaps, light/dark theme toggle, interactive sorting/filtering, and inline SVG charts).

### `src/plpredict/cli.py` — Command-Line Interface
Entrypoint `plpredict` (configured in `pyproject.toml`) with six subcommands:
- `plpredict refresh [--from-season 2016] [--force] [--with-spi]`
- `plpredict check`
- `plpredict backtest --season YEAR [--refit-days 28] [--half-life 365] [--ridge 1.0]`
- `plpredict simulate [--season YEAR] [--sims 10000]`
- `plpredict tune [--tune-seasons 2018-2022] [--holdout-seasons 2023-2025] [--ridges 0.001,0.1,1,3,10,30] [--half-lives 180,365,730]`
- `plpredict dashboard [--season YEAR] [--out docs] [--sims 10000] [--skip-backtest]`

### `tests/` — Automated Test Suite
- `tests/test_pipeline.py`: Unit tests for team-name aliases, date parsing, unplayed-row dropping, SPI schema detection, idempotent DuckDB upserts, and all 4 data-quality checks.
- `tests/test_model.py`: Synthetic-league tests verifying that `DixonColes` recovers known attack/defence strengths, beats climatology in walk-forward backtests without data leakage, and produces coherent season simulations.
- `tests/test_dashboard.py`: Tests `calibration_bins()`, `build_dashboard_data()`, and `render_dashboard()` end-to-end on an in-memory DuckDB database.

### `.github/workflows/refresh.yml` — CI/CD Automation
Runs on **Mondays & Thursdays at 06:00 UTC**, on manual `workflow_dispatch`, and on pushes to `main`:
1. Installs dependencies and runs `ruff check src tests` + `pytest -q`.
2. Runs `plpredict refresh --with-spi` (data ingestion + quality gates).
3. Runs `plpredict dashboard` to rebuild `docs/`.
4. On scheduled/manual runs, commits and pushes updated `docs/` to `main` (which updates GitHub Pages) and uploads `data/plpredict.duckdb` as a workflow artifact.

---

## 5. Statistical Model: Time-Decayed Dixon-Coles (Deep Dive)

### Why Poisson Goals + Dixon-Coles instead of a Direct Classifier?
A direct 3-class classifier (Home / Draw / Away) only outputs match-outcome probabilities. Modelling **goal counts** directly gives two major advantages:
1. **Scoreline-level probabilities**: Goal distributions naturally produce expected goals ($\lambda, \mu$) and full score matrices $P(X=i, Y=j)$.
2. **Season simulation**: Monte Carlo season simulation requires simulated goals scored and conceded to compute **goal difference** and **goals for** tie-breakers in the Premier League table.

### Equations (`model.py`)
Each team $i$ has two latent log-strength parameters:
- **Attack ($\alpha_i$)**: propensity to score (higher = stronger attack).
- **Defence ($\delta_i$)**: propensity to prevent goals (higher = stronger defence).

For a match between home team $h$ and away team $a$, expected goals are:

$$\lambda_{ha} = \exp(\alpha_h - \delta_a + \gamma)$$
$$\mu_{ha} = \exp(\alpha_a - \delta_h)$$

where $\gamma$ (`home_adv`) is the league-wide home advantage parameter.

#### Low-Score Correction ($\tau$)
Independent Poisson models slightly underpredict `0–0` and `1–1` draws and overpredict `1–0` and `0–1` scorelines. Following Dixon & Coles (1997), a single correlation parameter $\rho \in [-0.3, 0.3]$ adjusts the four low-score cells:

$$\tau(x, y) = \begin{cases} 1 - \lambda \mu \rho & \text{if } (x, y) = (0, 0) \\ 1 + \lambda \rho & \text{if } (x, y) = (0, 1) \\ 1 + \mu \rho & \text{if } (x, y) = (1, 0) \\ 1 - \rho & \text{if } (x, y) = (1, 1) \\ 1 & \text{otherwise} \end{cases}$$

#### Time Decay, Identifiability & Regularization
- **Exponential time decay**: Each historical match of age $d$ days is weighted by $w = 0.5^{d / H}$ with default half-life $H = 365$ days, so ratings track current form without discarding long-term strength.
- **Zero-sum centering**: $\alpha$ and $\delta$ are centred around $0$ because only rating differences are identifiable.
- **Ridge penalty**: An L2 penalty (`ridge = 1.0`, selected via `plpredict tune` across `2018`–`2022` and validated on `2023`–`2025` holdout) shrinks extreme ratings for teams with few matches.
- **Promoted-team prior**: Teams with no prior Premier League history receive the **25th-percentile** attack and defence ratings (`default_attack`, `default_defence`). *(Known simplification; Championship/squad-value priors are on the roadmap.)*

---

## 6. Evaluation Metrics

All four metrics below follow **lower is better**:
- **Brier Score**: Mean squared error across the `(H, D, A)` probability vector, $\frac{1}{N}\sum_i \sum_{k \in \{H,D,A\}} (p_{ik} - o_{ik})^2$. Ranges from `0` (perfect) to `2` (worst).
- **Ranked Probability Score (RPS)**: Penalizes probability mass placed further from the realized outcome on the ordered scale `Home > Draw > Away` (e.g., predicting Home when Away wins is penalized more than predicting Draw when Away wins).
- **Log Loss**: $-\frac{1}{N}\sum_i \log(p_{i, \text{actual}})$; heavily penalizes confident wrong predictions.
- **Expected Calibration Error (ECE)**: Weighted average of $|\text{observed frequency} - \text{mean predicted probability}|$ across 10 probability bins. An ECE near `0.01` means when the model says `60%`, that outcome happens ~`59–61%` of the time.

---

## 7. Dashboard Variable Glossary (`docs/`)

### Summary Strip & Model Parameters
| Variable | Meaning |
| :--- | :--- |
| **Matches Played** | Completed fixtures in the current season vs. total 380 double round-robin fixtures. |
| **Title Favourite** | Club with the highest simulated `WIN LEAGUE` probability. |
| **Home Advantage** | Fitted `home_adv` ($\gamma$) in log-goals ($\exp(\gamma) \approx$ multiplicative home scoring boost). |
| **Dixon-Coles ρ** | Low-score correlation parameter ($\rho$) adjusting `0–0`, `1–0`, `0–1`, `1–1` probabilities. |

### Season Forecast Table
| Column | Meaning |
| :--- | :--- |
| **MP / GD / PTS** | Current real-world Matches Played, Goal Difference, and League Points. |
| **ATT** | Fitted attack log-strength ($\alpha_i$). Positive = above-average scoring rate; `0.00` = league average. |
| **DEF** | Fitted defence log-strength ($\delta_i$). Positive = concedes fewer goals than average. |
| **PROJ. PTS** | Mean final points across 10,000 Monte Carlo season simulations (`exp_points`). |
| **WIN LEAGUE** | Percentage of simulations where the club finishes 1st (`p_title`). |
| **TOP 4** | Percentage of simulations where the club finishes 1st–4th (`p_top4`). |
| **RELEGATE** | Percentage of simulations where the club finishes 18th–20th (`p_relegation`). |

### Remaining Matches & Track Record
| Variable | Meaning |
| :--- | :--- |
| **xG (e.g., `1.84 – 0.92 xG`)** | Model expected goals ($\lambda, \mu$) for Home vs. Away. |
| **Pre-Match Probs (H / D / A)** | Stacked bar showing Home Win %, Draw %, and Away Win %. |
| **Pick / Hit** | Model's highest-probability outcome (`Home`/`Draw`/`Away`) and whether it matched the actual result (`✓ Hit` / `✗ Miss`). |

---

## 8. Known Limitations & Roadmap

1. **Goals-only ratings**: No xG, injuries, transfers, or squad market values yet (which 538 SPI used).
2. **Promoted-team prior**: Newly promoted teams default to the 25th-percentile Premier League rating rather than Championship (`E1`) strength.
3. **Independent remaining matches**: `simulate_season()` keeps team ratings fixed across the rest of the season rather than updating ratings mid-simulation.
4. **No upcoming kickoff dates**: `football-data.co.uk` only publishes played results, so Remaining Matches are grouped by club without scheduled dates.
5. **Next planned upgrades**: Live fixture schedule ingestion, explicit DuckDB Bronze/Silver/Gold SQL marts with a `pipeline_runs` observability table, Championship promoted-team priors, and xG integration.
