# plpredict

A data-engineering-first rebuild of FiveThirtyEight's Premier League predictions
(the old SPI-based match probabilities and season simulations).

**Status: pipeline + model + backtested + static dashboard.** Ingestion, storage, cleaning,
data-quality checks, a Dixon-Coles match model, Monte Carlo season simulation, a walk-forward
backtest, and a FiveThirtyEight-inspired static dashboard (`docs/`) are implemented and tested
against real Premier League results (`2016/17`–`2026/27`) and archived FiveThirtyEight SPI
forecasts (`2016/17`–`2022/23`).

## Architecture

```
football-data.co.uk (results) ─┐
                               ├─► data/raw/  (bronze: untouched downloads, cached)
538 SPI archive (benchmark) ───┘        │
                                        ▼  clean.py (canonical team names, drop unplayed)
                                  DuckDB: matches, spi_pl   (silver)
                                        │
                                        ▼  checks.py (quality gates, non-zero exit on failure)
                                        │
                                        ▼  model.py   Dixon-Coles, time-decayed
                                        ▼  simulate.py  Monte Carlo season (title / top 4 / relegation)
                                        ▼  backtest.py  walk-forward vs baseline and archived 538
                                        ▼  dashboard.py static site -> docs/ (HTML/CSS/JS + JSON)
```

### The model

Each team has an attack and a defence rating. Goals are Poisson with a Dixon-Coles correction
for low scores, and older matches are down-weighted with an exponential half-life (default 365
days). Newly promoted teams, which have no history, get the 25th-percentile rating. This is a
known simplification: a better prior would use the Championship or squad market values, which
the original 538 model also used.

The backtest refits only on matches played before each block (default every 28 days), then
scores predictions with Brier, ranked probability score and log loss against a climatology
baseline and, when the file is available, 538's archived forecasts on the same matches.

Design choices worth noting:

- **Idempotent loads.** `matches` has a primary key on (date, home, away) and uses upsert, so
  re-running never duplicates rows and corrected scores overwrite old ones.
- **Raw files are kept.** Every step after download can re-run offline.
- **Canonical team names.** One alias map joins sources that spell clubs differently.
- **Quality gates.** Checks cover result-vs-score consistency, impossible values, 20 teams per
  season, and duplicate fixtures. A failing check makes the CLI (and CI) exit non-zero.
- **Resilient fetching.** Retries with backoff for server/network errors, no retries on 4xx,
  multiple mirrors for the benchmark data, and one failed old season does not abort the run.

## Installation & Quick start

Requires Python 3.10+.

### 1. Clone and install

**macOS / Linux:**
```bash
git clone https://github.com/<your-username>/pl-predictor.git
cd pl-predictor
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

**Windows (PowerShell):**
```powershell
git clone https://github.com/<your-username>/pl-predictor.git
cd pl-predictor
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

**Windows (Git Bash):**
```bash
git clone https://github.com/<your-username>/pl-predictor.git
cd pl-predictor
python -m venv .venv
source .venv/Scripts/activate
pip install -e ".[dev]"
```

### 2. Run tests, pipeline & dashboard

```bash
# Run unit tests and linter
pytest
ruff check src tests

# Download Premier League results + 538 SPI benchmark and run quality checks
plpredict refresh --from-season 2016 --with-spi
plpredict check

# Evaluate walk-forward accuracy, tune hyperparameters, or simulate the current season
plpredict backtest --season 2024
plpredict tune --ridges 0.001,0.1,1,3,10,30 --half-lives 180,365,730
plpredict simulate --season 2026

# Tune ridge shrinkage and time-decay half-life. Settings are ranked on the tune seasons and
# re-scored on holdout seasons they were never ranked on; 'early' = first 120 matches of a season
plpredict tune --tune-seasons 2018-2022 --holdout-seasons 2023-2025

# Generate the static dashboard in docs/
plpredict dashboard --season 2026
```

### 3. Preview the dashboard locally

Because the dashboard loads `docs/data.json` via `fetch`, serve `docs/` over HTTP:

```bash
python -m http.server 8000 -d docs
```

Then open `http://localhost:8000` in your browser (or `http://<your-pc-ip>:8000` from another device on the same Wi-Fi using `--bind 0.0.0.0`).

Data lives in `data/plpredict.duckdb`; query it with any DuckDB client.

## Dashboard

The static site in `docs/` (`plpredict dashboard`) follows the editorial style of FiveThirtyEight's classic Club Soccer Predictions with a light/dark mode toggle:

- **Season Forecast**: Sortable league table with current `MP`, `GD`, `PTS`, model `ATT` / `DEF` log-strengths, `PROJ. PTS`, and probability heatmap cells (`WIN LEAGUE`, `TOP 4`, `RELEGATE`).
- **Remaining Matches**: Every remaining unplayed `(home, away)` pairing grouped and filterable by club, with expected goals and Home / Draw / Away probability bars.
- **Track Record**: Current-season out-of-sample pre-match predictions scored match-by-match against actual results, with top-pick accuracy, Brier, and log loss.
- **Backtest & Ratings**: Interactive metric switcher (`Brier Score`, `Ranked Prob. Score`, `Log Loss`) comparing `plpredict`, Climatology, and 538 SPI across seasons, a probability calibration (reliability) diagram with ECE, and an Attack vs. Defence scatter plot.

## Known limitations

- **The 538 benchmark data is not in the fivethirtyeight/data GitHub repo.** That repo only
  holds a README linking to CSVs hosted on 538's own server. The loader tries that URL, a
  DataHub mirror and a Wayback Machine copy. If none work, download the CSV yourself and save
  it as `data/raw/spi_matches.csv`.
- The live download from football-data.co.uk and the three SPI mirrors could not be tested
  where this skeleton was built (network allowlist). Unit tests use fixtures; run
  `plpredict refresh` once on your machine to confirm the live path.
- The model uses only goals, not xG, injuries, transfers or market values, so expect it to be
  less accurate than 538's SPI. Measure the gap with `plpredict backtest` rather than assume.
- The simulation treats each remaining match as independent and ignores mid-season rating
  updates, so its probabilities are slightly overconfident about the table's final shape.
- Tie-breaks use points, goal difference and goals scored, then a coin flip (not head-to-head).

## Backtest results

Walk-forward backtest (`refit_days=28`, `half_life_days=365`, `ridge=1.0`; lower is better):

| Season | Matches | Model (Brier / RPS / LogLoss) | Climatology (Brier / RPS / LogLoss) | 538 SPI (Brier / RPS / LogLoss) |
| :--- | :---: | :--- | :--- | :--- |
| 2017/18 | 380 | 0.5737 / 0.1917 / 0.9665 | 0.6470 / 0.2264 / 1.0710 | **0.5632 / 0.1875 / 0.9475** |
| 2018/19 | 380 | 0.5276 / 0.1879 / 0.9033 | 0.6303 / 0.2377 / 1.0441 | **0.5215 / 0.1856 / 0.8908** |
| 2019/20 | 380 | **0.5744 / 0.1978 / 0.9679** | 0.6442 / 0.2302 / 1.0657 | 0.5799 / 0.2006 / 0.9794 |
| 2020/21 | 380 | 0.6117 / 0.2194 / 1.0274 | 0.6647 / 0.2469 / 1.0905 | **0.6030 / 0.2158 / 1.0151** |
| 2021/22 | 380 | 0.5658 / 0.1954 / 0.9559 | 0.6479 / 0.2350 / 1.0696 | **0.5594 / 0.1920 / 0.9458** |
| 2022/23 | 380 | 0.5955 / 0.2098 / 0.9993 | 0.6337 / 0.2286 / 1.0508 | **0.5815 / 0.2032 / 0.9780** |
| 2023/24 | 380 | **0.5460 / 0.1894 / 0.9268** | 0.6368 / 0.2337 / 1.0535 | — |
| 2024/25 | 380 | **0.5923 / 0.2046 / 0.9902** | 0.6562 / 0.2355 / 1.0818 | — |
| 2025/26 | 380 | **0.6140 / 0.2077 / 1.0234** | 0.6565 / 0.2278 / 1.0851 | — |
| 2026/27 *(partial)* | 120 | **0.6312 / 0.2169 / 1.0549** | 0.6586 / 0.2287 / 1.0875 | — |

## Next steps

1. ~~Run the real backtest and record the numbers here.~~ (Done)
2. ~~Build the static dashboard in `docs/`.~~ (Done)
3. ~~Add calibration plots and a live prediction track record scored against results.~~ (Done)
4. ~~Technical design doc ([DESIGN.md](DESIGN.md)) and codebase readability refactor.~~ (Done)
5. ~~Automate `docs/` refresh in `.github/workflows/refresh.yml` for GitHub Pages.~~ (Done)
6. ~~**Live fixture schedule**: Ingest upcoming fixture dates (e.g., `football-data.org` / FPL API) so Remaining Matches show kickoff dates.~~ (Done)
7. **Data-engineering upgrade**: Add explicit Bronze/Silver/Gold layers in DuckDB (raw audit tables, SQL Gold marts for standings/ratings/predictions), a `pipeline_runs` observability table (row counts, checksums, check status), and typed schema contracts.
8. **Model improvements**: Add a promoted-team prior (e.g., Championship `E1` data) and xG (FBref / Understat), validating each in walk-forward backtest.
