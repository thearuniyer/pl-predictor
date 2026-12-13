# plpredict

A data-engineering-first rebuild of FiveThirtyEight's Premier League predictions: match
probabilities, simulated final tables, and an honest scorecard of how good the forecasts are.

**Status:** working end to end. It downloads real results (2016/17 to the current season),
cleans and checks them, fits a Dixon-Coles goals model, simulates the season 10,000 times,
backtests itself against FiveThirtyEight's archived forecasts, and publishes a static dashboard
(`docs/`) that GitHub Actions refreshes every day.

> New to the codebase? Read **[DESIGN.md](DESIGN.md)**. It explains every file, table, equation
> and dashboard column, in plain English first and exact detail second.

## Headline results

Scored on three "lower is better" measures (Brier, RPS, log loss; see the table below):

- The model beats the naive climatology baseline in **every** season, on all three measures.
- It trails FiveThirtyEight's SPI in **5 of the 6** seasons where both exist (2017/18 to
  2022/23) and wins one (2019/20). That gap is expected: this model uses goals only, while SPI
  also used shot-based xG and market values.
- 538 stopped publishing after 2022/23, so later seasons compare against climatology only.

## How it works

```
football-data.co.uk (results) ──┐
538 SPI archive (benchmark) ────┼─► data/raw/  (bronze: untouched downloads, cached on disk)
Fantasy Premier League API ─────┘        │
 (upcoming fixture dates)                ▼  clean.py: canonical team names, drop unplayed rows
                                  DuckDB: matches, spi_pl, fixtures   (silver)
                                         │
                                         ▼  checks.py: quality gates (non-zero exit on failure)
                                         │
                  model.py  ─►  Dixon-Coles attack/defence ratings, time-decayed
                  simulate.py ► 10,000 Monte Carlo seasons: title / top 4 / relegation odds
                  backtest.py ► walk-forward accuracy vs climatology and archived 538
                  dashboard.py ► docs/data.json + static HTML/CSS/JS  (gold)
```

In one paragraph: every team gets an attack and a defence rating. Goals are modelled as Poisson
counts with a correction for low scores, and older matches count for less (half-life 365 days).
Ratings are shrunk toward average (ridge = 1.0, chosen with `plpredict tune`) so a club with a
handful of games isn't rated from noise. Newly promoted clubs start at the 25th-percentile
rating. The backtest only ever trains on matches played *before* the ones it predicts.

### Design choices worth knowing

- **Idempotent loads.** `matches` is keyed on (date, home, away) and upserted, so re-running
  never duplicates rows and a corrected score overwrites the old one.
- **Raw files are kept.** After the first download the cleaning, checks, model, simulation and
  dashboard all run offline. The upcoming-fixtures feed is the exception: it is re-fetched on
  each `refresh`.
- **Canonical team names.** One alias map joins sources that spell clubs differently, and
  anything that fails to match is reported rather than silently dropped.
- **Quality gates.** Result-vs-score consistency, impossible values, 20 teams per season and
  duplicate fixtures. A failing gate makes the CLI (and CI) exit non-zero.
- **Resilient fetching.** Retries with backoff for server errors, no retries on 4xx, several
  mirrors for the benchmark data, and one bad old season does not abort the run.
- **Optional extras fail soft.** 538 benchmark data and fixture dates are nice-to-have: if
  they can't be loaded you get a warning and the rest still works.

## Quick start

Requires Python 3.10 or newer.

### 1. Clone and install

**macOS / Linux**
```bash
git clone https://github.com/thearuniyer/pl-predictor.git
cd pl-predictor
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

**Windows (PowerShell)**
```powershell
git clone https://github.com/thearuniyer/pl-predictor.git
cd pl-predictor
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

**Windows (Git Bash)**: use forward slashes, because bash treats `\` as an escape character.
```bash
git clone https://github.com/thearuniyer/pl-predictor.git
cd pl-predictor
python -m venv .venv
source .venv/Scripts/activate
pip install -e ".[dev]"
```

### 2. Run the checks, then the pipeline

```bash
pytest                      # unit tests
ruff check src tests        # linter
pip install -e ".[browser]" && playwright install chromium   # optional: enables the 9 browser tests

plpredict refresh --from-season 2016 --with-spi    # download, clean, load, run quality gates
plpredict backtest --season 2024                   # walk-forward accuracy for one season
plpredict simulate                                 # title / top-4 / relegation odds, current season
plpredict dashboard                                # rebuild the static site in docs/

# Or run the full checks + refresh + simulate + dashboard pipeline in one command:
plpredict run
```

### Command cheat sheet

| Command | What it does | Handy flags |
| :--- | :--- | :--- |
| `plpredict refresh` | Download results (plus fresher FPL results and fixture dates, and optionally 538), clean, load into DuckDB, run checks | `--from-season`, `--with-spi`, `--no-fixtures`, `--no-fpl-results`, `--force` (ignore the download cache) |
| `plpredict check` | Run the five data-quality checks on the database | none |
| `plpredict backtest` | Walk-forward backtest of one season vs climatology and 538 | `--season` (required), `--refit-days`, `--half-life`, `--ridge` |
| `plpredict simulate` | Monte Carlo odds for a season's final table | `--season`, `--sims`, `--half-life`, `--ridge` |
| `plpredict tune` | Grid-search ridge and half-life, then re-score on seasons not used to choose | `--tune-seasons`, `--holdout-seasons`, `--ridges`, `--half-lives`, `--quiet` |
| `plpredict dashboard` | Build `docs/index.html` and `docs/data.json` | `--season`, `--out`, `--sims`, `--skip-backtest` |
| `plpredict run` | Run `pytest`, `ruff`, `refresh --with-spi`, `simulate`, and `dashboard` in one command | `--skip-checks`, `--skip-backtest`, `--no-spi`, `--no-fixtures`, `--no-fpl-results`, `--force` |

Every command accepts `--db PATH` before the command name to use a different DuckDB file, and
`-v` for log output. Run `plpredict <command> --help` for the full list.

`plpredict tune` prints a progress line as each setting finishes. The default grid (18 settings
over 8 seasons) takes several minutes, so try a smaller one first, for example
`plpredict tune --ridges 0.001,1,10 --half-lives 365`.

### 3. Preview the dashboard

The page loads `data.json` with `fetch`, so open it through a local web server rather than by
double-clicking `index.html`:

```bash
python -m http.server 8000 -d docs
```

Then visit `http://localhost:8000`. To view it from a phone on the same Wi-Fi, add
`--bind 0.0.0.0` and use `http://<your-computer-ip>:8000`.

### 4. Publish it (GitHub Pages)

In the GitHub repo go to **Settings → Pages**, choose **Deploy from a branch**, branch `main`,
folder `/docs`. The workflow in `.github/workflows/refresh.yml` then keeps it fresh: every
day at 06:00 UTC it runs the tests, refreshes the data, rebuilds `docs/`, and
commits the result.

## Dashboard

A light/dark editorial-style site in the spirit of FiveThirtyEight's Club Soccer Predictions:

- **Season Forecast**: sortable table with current `MP`, `GD`, `PTS`, model `ATT` / `DEF`
  ratings, projected points, and probability heat-map cells (`WIN LEAGUE`, `TOP 4`, `RELEGATE`).
- **Remaining Matches**: every unplayed pairing with expected goals and Home / Draw / Away
  probability bars, viewable by club or as a dated schedule when kickoff dates are available.
- **Track Record**: this season's out-of-sample predictions scored match by match.
- **Backtest & Ratings**: metric switcher (Brier, RPS, log loss) across seasons, a calibration
  (reliability) diagram, and an attack-versus-defence scatter plot.

## Project layout

```
src/plpredict/    the package: config, ingest, clean, storage, checks, model,
                  simulate, backtest, dashboard, cli, and static/ (HTML, CSS, JS)
tests/            82 tests (pipeline, FPL results, model, dashboard, browser) on synthetic leagues
docs/             generated site (do not edit by hand; edit src/plpredict/static/)
data/             created on first run: raw downloads and the DuckDB file (git-ignored)
.github/workflows/refresh.yml    lint, test, refresh, rebuild, publish
DESIGN.md         the full technical guide
```

## Backtest results

Walk-forward backtest (`refit_days=28`, `half_life_days=365`, `ridge=1.0`). Each cell is
**Brier / RPS / log loss**; lower is better and bold marks the better of model and 538.

| Season | Matches | Model | Climatology | 538 SPI |
| :--- | :---: | :--- | :--- | :--- |
| 2017/18 | 380 | 0.5737 / 0.1917 / 0.9665 | 0.6470 / 0.2264 / 1.0710 | **0.5632 / 0.1875 / 0.9475** |
| 2018/19 | 380 | 0.5276 / 0.1879 / 0.9033 | 0.6303 / 0.2377 / 1.0441 | **0.5215 / 0.1856 / 0.8908** |
| 2019/20 | 380 | **0.5744 / 0.1978 / 0.9679** | 0.6442 / 0.2302 / 1.0657 | 0.5799 / 0.2006 / 0.9794 |
| 2020/21 | 380 | 0.6117 / 0.2194 / 1.0274 | 0.6647 / 0.2469 / 1.0905 | **0.6030 / 0.2158 / 1.0151** |
| 2021/22 | 380 | 0.5658 / 0.1954 / 0.9559 | 0.6479 / 0.2350 / 1.0696 | **0.5594 / 0.1920 / 0.9458** |
| 2022/23 | 380 | 0.5955 / 0.2098 / 0.9993 | 0.6337 / 0.2286 / 1.0508 | **0.5815 / 0.2032 / 0.9780** |
| 2023/24 | 380 | 0.5460 / 0.1894 / 0.9268 | 0.6368 / 0.2337 / 1.0535 | n/a |
| 2024/25 | 380 | 0.5923 / 0.2046 / 0.9902 | 0.6562 / 0.2355 / 1.0818 | n/a |
| 2025/26 | 380 | 0.6140 / 0.2077 / 1.0234 | 0.6565 / 0.2278 / 1.0851 | n/a |
| 2026/27 *(partial)* | 120 | 0.6312 / 0.2169 / 1.0549 | 0.6586 / 0.2287 / 1.0875 | n/a |

The partial row covers only the matches played so far, so treat it as provisional.

## Known limitations

- **Goals-only ratings.** No xG, injuries, transfers or squad values, so expect the model to stay
  behind 538's SPI. The backtest measures the gap rather than assuming it.
- **Promoted clubs** start at the 25th-percentile Premier League rating. A prior based on
  Championship results would be better.
- **Simulation simplifications.** Ratings stay fixed for the rest of the season and matches are
  independent, so probabilities are slightly overconfident about the final table. Ties are
  broken by points, goal difference, goals scored, then a coin flip (not head-to-head).
- **The freshest results are provisional.** football-data.co.uk updates a day or more after
  full time, so a match the Fantasy Premier League feed has already finished is loaded as
  `source = 'fpl'` and replaced when football-data catches up. A data-quality check fails the
  run if the two sources ever disagree on a score. Use `--no-fpl-results` for football-data only.
- **538 benchmark data comes from a mirror.** The `fivethirtyeight/data` GitHub repo only links
  to the CSVs. The loader tries 538's own URL, DataHub and a Wayback Machine copy. If none work,
  save the file as `data/raw/spi_matches.csv` yourself.

## Roadmap

Done: real backtest, static dashboard, calibration and track record, technical design doc,
automated Pages refresh, upcoming fixture dates, hyperparameter tuning with holdout seasons.

Next:

1. **Data-engineering upgrade.** Explicit bronze / silver / gold layers in DuckDB (raw audit
   tables, SQL marts for standings, ratings and predictions), a `pipeline_runs` table recording
   row counts, checksums and check status, and typed schema contracts.
2. **Model improvements.** A promoted-team prior from Championship (`E1`) data, and xG from
   FBref or Understat. Validate each in the walk-forward backtest before adopting it.
