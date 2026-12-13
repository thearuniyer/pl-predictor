# Technical Design Document: `plpredict`

> **How to read this document.** Every section pairs a plain-English explanation (for readers newer
> to software or statistics) with the exact engineering and mathematical detail (for experienced
> engineers). Skim the plain-English parts first, then dive into the detail where you need it.
> Taken together this is a complete map of every file, table, equation, command and dashboard
> column in the project.

## Contents

1. [Big Picture: What `plpredict` Does](#1-big-picture-what-plpredict-does)
2. [System Architecture & Data Flow](#2-system-architecture--data-flow)
3. [Data Storage: Where Everything Lives](#3-data-storage-where-everything-lives)
4. [Module-by-Module Codebase Guide](#4-module-by-module-codebase-guide)
5. [Statistical Model: Time-Decayed Dixon-Coles](#5-statistical-model-time-decayed-dixon-coles)
6. [Season Simulation (Monte Carlo)](#6-season-simulation-monte-carlo)
7. [Evaluation Metrics](#7-evaluation-metrics)
8. [Hyperparameters & Tuning](#8-hyperparameters--tuning)
9. [The Dashboard Front End](#9-the-dashboard-front-end)
10. [CI/CD Automation](#10-cicd-automation)
11. [Testing Guide](#11-testing-guide)
12. [Dashboard Variable Glossary](#12-dashboard-variable-glossary)
13. [Known Limitations & Roadmap](#13-known-limitations--roadmap)
14. [Cookbook: How Do I...?](#14-cookbook-how-do-i)
15. [Troubleshooting](#15-troubleshooting)
16. [Plain-English Glossary](#16-plain-english-glossary)

---

## 1. Big Picture: What `plpredict` Does

`plpredict` predicts English Premier League football matches and final league tables, then
publishes the predictions as a website and grades itself against what actually happened.

**The idea in one analogy.** Imagine rating every club with two numbers: how good they are at
*scoring* and how good they are at *not conceding*. Given two clubs, those numbers tell you how
many goals each side is likely to score. Turn "likely goals" into probabilities of every
scoreline, and you can price a win, draw or loss. Do that for every remaining fixture, play out
the rest of the season 10,000 times on a computer, and count how often each club wins the league,
finishes top four, or gets relegated.

In order, it does four things:

1. **Collects** historical results (from `football-data.co.uk`), archived FiveThirtyEight
   forecasts (`spi_matches.csv`), and, from the public Fantasy Premier League API, upcoming
   fixture dates and the latest finished results (which arrive before football-data's).
2. **Cleans and checks** the data so team names match across sources and bad rows never reach
   the model.
3. **Learns team strengths** with a statistical model called Dixon-Coles, then simulates the rest
   of the season 10,000 times for title, top-4 and relegation odds.
4. **Publishes** a static website in `docs/` (hosted on GitHub Pages) and scores its own past
   predictions against real results.

**Quick facts**

| | |
| :--- | :--- |
| Language | Python 3.10+ (CI uses 3.12); the website is plain HTML, CSS and JavaScript |
| Main libraries | `pandas`, `numpy`, `scipy` (model fitting), `duckdb` (storage), `requests` (downloads) |
| Dev tools | `pytest` (tests), `ruff` (linter) |
| Entry point | the `plpredict` command, defined in `pyproject.toml` and implemented in `cli.py` |
| Database | one embedded DuckDB file, `data/plpredict.duckdb`; no server to run |
| Output | `docs/index.html` plus `docs/data.json`, served by GitHub Pages |

---

## 2. System Architecture & Data Flow

### 2.1 The big diagram

`plpredict` is a batch pipeline: it runs, writes its results to disk, and stops. There is no
running server. Raw downloads are cached on disk so that, once downloaded, almost everything
re-runs offline.

```mermaid
flowchart LR
    FD["football-data.co.uk<br/>season CSVs (E0)"] --> RAW
    SPI["538 SPI archive<br/>spi_matches.csv"] --> RAW
    FPL["Fantasy Premier League API<br/>fixtures + finished results (JSON)"] --> RAW
    RAW["Bronze: data/raw/<br/>untouched downloads"] -->|"clean.py"| DB["Silver: data/plpredict.duckdb<br/>matches, fpl_results, spi_pl, fixtures"]
    DB -->|"checks.py (5 gates)"| GATE{"All checks pass?"}
    GATE -->|"no"| FAIL["refresh exits with code 1<br/>(CI stops here)"]
    GATE -->|"yes"| OK["refresh exits with code 0"]
    DB --> MODEL["model.py<br/>Dixon-Coles fit"]
    MODEL --> SIM["simulate.py<br/>10,000 simulated seasons"]
    MODEL --> BT["backtest.py<br/>walk-forward scoring"]
    SIM --> DASH["dashboard.py<br/>docs/data.json"]
    BT --> DASH
    DASH --> SITE["Gold: docs/<br/>static website"]
```

Two details the diagram cannot show:

- The quality checks gate the `refresh` command's *exit code*. Other commands (`simulate`,
  `backtest`, `dashboard`) read the database directly and do not re-run the checks.
- The FPL feed (`fixtures` and `fpl_results`) is re-downloaded on every `refresh`; results CSVs
  for finished seasons are cached.
- Two sources report results. football-data.co.uk is authoritative but updates late; the FPL
  feed is fresher but provisional. [Section 3.2](#32-duckdb-tables-dataplpredictduckdb) explains how they are merged.

### 2.2 The life of a command

**What happens when you run `plpredict refresh --with-spi`** (`cli.py: cmd_refresh`):

1. Opens (or creates) `data/plpredict.duckdb` and makes sure the `matches` table exists.
2. For each season from `--from-season` (default 2016) to the current one, downloads that
   season's CSV into `data/raw/`. The current season is always re-downloaded; older ones come
   from the cache unless you pass `--force`.
3. Cleans each CSV (`clean_footballdata`) and **upserts** it into `matches`. A failure in an old
   season is printed and skipped; a failure in the *current* season stops the run with exit 1.
4. With `--with-spi`: loads the 538 file, extracts the Premier League rows, and replaces the
   `spi_pl` table. On any failure, it prints a warning and **drops** `spi_pl` so a stale table
   can never be used by mistake.
5. Unless both `--no-fixtures` and `--no-fpl-results` are given: downloads the FPL feed once
   (a failure prints `fpl feed: SKIPPED` and moves on). Then, unless `--no-fpl-results`:
   cleans its finished matches (`clean_fpl_results`), replaces the `fpl_results` table, and
   adds any match football-data does not have yet to `matches` with `source = 'fpl'`
   (`merge_fpl_results`). Unless `--no-fixtures`: cleans the unfinished matches and replaces
   the `fixtures` table.
6. Runs the five data-quality checks and exits `0` (all pass) or `1` (any fail).

**What happens when you run `plpredict dashboard`** (`cli.py: cmd_dashboard`):

1. Loads every row of `matches`, plus `spi_pl` and `fixtures` if they exist.
2. Fits the model on all matches (`model.fit`).
3. Simulates the rest of the season (`simulate.simulate_season`).
4. Builds the standings, remaining-fixtures list, and (unless `--skip-backtest`) a walk-forward
   backtest of every season that has enough earlier data, plus calibration curves and the
   current season's track record.
5. Writes `docs/data.json` and copies the three static front-end files into `docs/`.

### 2.3 Why it is built this way

- **Bronze layer (`data/raw/`).** Raw downloads are saved untouched. If cleaning logic changes,
  you re-run it without touching the network, and you can always inspect exactly what the source
  sent.
- **Silver layer (`data/plpredict.duckdb`).** Cleaned tables live in one embedded analytical
  database. [DuckDB](https://duckdb.org/) needs no server, handles SQL and DataFrames equally
  well, and a single file is easy to back up or ship as a CI artifact.
- **Gold layer (`docs/`).** Rather than running a live backend, `dashboard.py` pre-computes
  everything into `data.json`. GitHub Pages can serve it for free, and the site cannot go down
  because there is nothing running to crash.
- **Idempotent loads.** Running `refresh` twice gives the same database as running it once.
- **Fail loudly on core data, softly on extras.** Bad results data stops the pipeline; missing
  538 benchmarks, fixture dates or FPL results only produce a warning (the run then uses
  football-data alone).
- **The authoritative source wins.** An FPL row is a placeholder: the first time football-data
  reports the same match, it replaces the FPL row, and a check compares the two scores.

---

## 3. Data Storage: Where Everything Lives

### 3.1 File system layout

| Path | Layer / role | In Git? |
| :--- | :--- | :--- |
| `data/raw/footballdata_E0_XXYY.csv` | **Bronze.** One raw CSV per season; `2627` means 2026/27. | No |
| `data/raw/spi_matches.csv` | **Bronze.** FiveThirtyEight's archived global club SPI file. | No |
| `data/raw/fpl_bootstrap.json` | **Bronze.** FPL club list (ids and names). | No |
| `data/raw/fpl_fixtures.json` | **Bronze.** FPL fixtures with kickoff times, matchweeks and, once played, scores. | No |
| `data/plpredict.duckdb` | **Silver.** Database with `matches`, `fpl_results`, `spi_pl`, `fixtures`. | No |
| `src/plpredict/` | The Python package: pipeline, model, CLI. | Yes |
| `src/plpredict/static/` | **Source of truth** for the website's HTML, CSS and JS. | Yes |
| `docs/` | **Gold.** Generated website (copies of `static/` plus `data.json`). | Yes |
| `tests/` | The `pytest` suite. | Yes |
| `.github/workflows/refresh.yml` | The scheduled automation. | Yes |

`data/` is created on first run and is listed in `.gitignore`, so a fresh clone has no data until
you run `plpredict refresh`. **Never edit files in `docs/` by hand**: the next `plpredict
dashboard` overwrites them. Edit `src/plpredict/static/` instead.

### 3.2 DuckDB tables (`data/plpredict.duckdb`)

#### `matches`: finished results (Silver, always present)

Created in `storage.py`. One row per played match.

```sql
CREATE TABLE IF NOT EXISTS matches (
    date DATE NOT NULL,
    season INTEGER NOT NULL,       -- start year: 2026 means the 2026/27 season
    home_team VARCHAR NOT NULL,    -- canonical club name
    away_team VARCHAR NOT NULL,    -- canonical club name
    home_goals INTEGER NOT NULL,
    away_goals INTEGER NOT NULL,
    result VARCHAR NOT NULL,       -- 'H' home win, 'D' draw, 'A' away win
    source VARCHAR DEFAULT 'football-data',  -- 'football-data' or 'fpl' (provisional)
    ingested_at TIMESTAMP,         -- when this row was last written (UTC)
    PRIMARY KEY (date, home_team, away_team)
);
```

- **Idempotency.** `upsert_matches()` runs `INSERT ... ON CONFLICT (date, home_team, away_team)
  DO UPDATE`. Re-running `refresh` never duplicates rows, and if a source corrects a score the
  existing row is updated in place.
- **Two sources, one winner.** Rows from football-data.co.uk (`source = 'football-data'`) are
  authoritative. A match that only the FPL feed has finished so far is stored with
  `source = 'fpl'`. When football-data reports the same pairing in the same season, its row
  replaces the FPL one, even if the two sources date the match differently. FPL rows are
  rebuilt from `fpl_results` on every refresh, so they never go stale and never overwrite a
  football-data row.
- **Each load replaces its seasons.** `upsert_matches` treats a football-data frame as the whole
  truth for the seasons it contains, so a club renamed by an alias or a match whose date moved
  cannot leave an old row behind (which would show up as an extra club or a duplicate fixture).
- **Old databases.** A database created before these columns existed is upgraded in place by
  `connect()` (`ALTER TABLE ... ADD COLUMN`); its existing rows count as football-data.
- **Season numbering.** The season is identified by the year it *starts*. August onward belongs
  to that calendar year's season (`cli.current_season_start`).

#### `spi_pl`: archived 538 forecasts (Silver, optional)

Created by `replace_table(con, "spi_pl", spi)`, which does `CREATE OR REPLACE TABLE`. Holds only
Premier League rows from `spi_matches.csv`, covering the seasons that file contains for the
Premier League (2016/17 to 2022/23 in practice; 538 stopped publishing after that).

| Column | Meaning |
| :--- | :--- |
| `date`, `season`, `home_team`, `away_team` | Identify the match (`team1` in 538's file is the home side) |
| `spi1`, `spi2` | 538's Soccer Power Index rating for home and away team |
| `prob1`, `probtie`, `prob2` | 538's forecast probability of home win, draw, away win |
| `proj_score1`, `proj_score2` | 538's projected goals |
| `score1`, `score2` | Actual goals |
| `xg1`, `xg2`, `nsxg1`, `nsxg2` | Shot-based and non-shot expected goals, when present |

It is used only as an external benchmark by `backtest.compare` and `dashboard.py`. Matches are
joined on `(season, home_team, away_team)`, **not** on date, because dates can differ by a day
between sources.

#### `fpl_results`: finished matches from the FPL feed (Silver, optional)

Created by `replace_table(con, "fpl_results", ...)` on every refresh, with the same seven
columns as the first part of `matches` (`date`, `season`, `home_team`, `away_team`,
`home_goals`, `away_goals`, `result`). It holds *every* finished match the feed reports for
the current season, including those football-data already has, because the `source_agreement`
check needs both sides to compare. Only the matches missing from football-data are copied into
`matches`. Kickoff times are converted to UK time to get the date, as football-data dates
its rows.

#### `fixtures`: upcoming schedule (Silver, optional)

Created by `replace_table(con, "fixtures", ...)` from the FPL API.

| Column | Meaning |
| :--- | :--- |
| `season` | Season start year |
| `matchweek` | FPL "event" (gameweek) number; can be null for unscheduled games |
| `kickoff_utc` | Kickoff time as `YYYY-MM-DDTHH:MM:SSZ`, or null |
| `date` | Date part of the kickoff, or null |
| `home_team`, `away_team` | Canonical club names |

Finished fixtures are dropped. `dashboard.py` looks fixtures up by `(home, away)`, which is
unique within a season because each ordered pairing is played exactly once.

### 3.3 `docs/data.json`: the dashboard payload (Gold)

Generated by `dashboard.build_dashboard_data()` and fetched by `app.js`. Top-level keys:

| Key | Contents |
| :--- | :--- |
| `meta` | `season`, `season_label` (e.g. `2026/27`), `generated_at` (UTC), `last_match_date`, `matches_played`, `fixtures_remaining`, `n_sims`, `home_adv`, `rho`, `half_life_days` |
| `standings` | One object per club: real table stats (`mp`, `w`, `d`, `l`, `gf`, `ga`, `gd`, `pts`), model ratings (`attack`, `defence`, `rating` = attack + defence) and forecasts (`exp_points`, `exp_position`, `p_title`, `p_top4`, `p_relegation`) |
| `fixtures` | One object per unplayed pairing: `home`, `away`, `xg_home`, `xg_away`, `p_home`, `p_draw`, `p_away`, plus `date`, `kickoff_utc`, `matchweek` (null when no schedule is loaded) |
| `backtest` | One row per season: `season`, `label`, `n`, and `models` with `brier`, `rps`, `log_loss` for the model, climatology and (where matched) 538 |
| `calibration` | `model` and `spi`, each with `ece`, `n_outcomes` and `bins` (`bin_low`, `bin_high`, `count`, `mean_pred`, `obs_freq`) |
| `track_record` | `summary` (`n`, `hits`, `accuracy`, `brier`, `rps`, `log_loss`) and `matches` (one object per predicted match, newest first) |

### 3.4 Looking inside the database

DuckDB is just a file. From Python:

```python
import duckdb
con = duckdb.connect("data/plpredict.duckdb", read_only=True)
print(con.sql("SELECT season, COUNT(*) AS matches FROM matches GROUP BY 1 ORDER BY 1"))
print(con.sql("SELECT * FROM matches ORDER BY date DESC LIMIT 5"))
```

Or with the DuckDB command-line tool: `duckdb data/plpredict.duckdb`.

DuckDB allows only one read-write process at a time. If you get a "could not set lock on file"
error, another program (a notebook, a second terminal) still has the file open.

### 3.5 What gets regenerated, and when

| Thing | Rebuilt by | Safe to delete? |
| :--- | :--- | :--- |
| `data/raw/*` | `plpredict refresh` (current season always; others only if missing or `--force`) | Yes; re-downloaded |
| `data/plpredict.duckdb` | `plpredict refresh` (upserts) | Yes; rebuilt from `data/raw/` |
| `docs/*` | `plpredict dashboard` | Yes, but it is committed to Git and served by Pages |

To start completely fresh, delete the `data/` folder and run `plpredict refresh --with-spi`.

---

## 4. Module-by-Module Codebase Guide

### 4.1 The map at a glance

| File | Its one job |
| :--- | :--- |
| `config.py` | Paths, source URLs and the season-code helper |
| `ingest.py` | Download files reliably and cache them in `data/raw/` |
| `clean.py` | Turn raw, messy source data into clean, consistently named tables |
| `storage.py` | Read and write the DuckDB database |
| `checks.py` | Five data-quality tests that can fail the pipeline |
| `model.py` | The Dixon-Coles model: fit ratings, predict scorelines |
| `simulate.py` | Play out the rest of the season 10,000 times |
| `backtest.py` | Grade the model honestly; tune its settings |
| `dashboard.py` | Assemble everything into `data.json` and write the site |
| `static/` | The website itself: HTML, CSS, JavaScript |
| `cli.py` | The `plpredict` command and its six subcommands |
| `__init__.py` | Marks the package and holds `__version__` |

Dependencies point one way: `cli` calls everything; `dashboard` calls `model`, `simulate`,
`backtest` and `storage`; `backtest` and `simulate` call `model`; `ingest` and `clean` depend
only on `config`. Nothing below `cli.py` imports it.

### 4.2 `src/plpredict/config.py`: central configuration

*In plain English: the one place that knows where things live and where to download from.*

- Paths: `ROOT`, `DATA_DIR`, `RAW_DIR`, `DB_PATH`.
- Source URLs: `FOOTBALL_DATA_URL` (`.../mmz4281/{code}/E0.csv`; `E0` is the Premier League),
  `SPI_ARCHIVE_URLS` (three mirrors tried in order), `FPL_BOOTSTRAP_URL`, `FPL_FIXTURES_URL`.
- `season_code(start_year)`: `2025` becomes `'2526'`, the folder name football-data.co.uk uses.

### 4.3 `src/plpredict/ingest.py`: downloading and bronze caching

*In plain English: fetch files from the internet without crashing on a hiccup, and keep a copy
so we never have to ask twice.*

- `fetch_bytes(url, retries=3, backoff=2.0, timeout=30)`: HTTP GET with exponential backoff. It
  waits 2 seconds after the first failure and 4 after the second (there is no wait after the
  final attempt). It gives up immediately on 4xx errors other than 429, because retrying a 404
  can never succeed. Sends a descriptive `User-Agent`.
- `cached_download(url, dest, refresh=False)`: returns the local file if it exists and
  `refresh` is false; otherwise downloads and saves it.
- `load_footballdata_season(start_year, refresh=False)`: reads
  `footballdata_E0_{code}.csv`, decoding as `latin-1` because older files contain stray
  non-UTF-8 bytes.
- `load_spi_archive(refresh=False)`: uses `data/raw/spi_matches.csv` if present; otherwise tries
  each mirror in order and keeps the first that works.
- `load_fpl_bootstrap(refresh=False)` and `load_fpl_fixtures(refresh=False)`: the two FPL JSON
  files (one download feeds both the fixtures and the finished results). `refresh` re-downloads them; the CLI always passes `refresh=True` for these.

### 4.4 `src/plpredict/clean.py`: normalization and schema alignment

*In plain English: different websites spell "Manchester United" five ways and write dates
differently. This file makes them all agree.*

- `CANONICAL_ALIASES` and `canonical_team(name)`: map variants (`"Man United"`, `"Spurs"`,
  `"Nott'm Forest"`, `"Wolves"`, `"Brighton"`...) to one canonical name.
- `_name_mapper(known_teams)`: returns the function that maps one source's club name to the
  canonical one (aliases first, then a case-insensitive match against names already stored).
  The 538 and both FPL cleaners share it.
- `parse_footballdata_dates(dates)`: parses `dd/mm/yyyy` first, then `dd/mm/yy` for older files.
  *Why explicit:* pandas' automatic date guessing can silently swap day and month on a date like
  `04/08/2024`, which would quietly corrupt the time-decay weights.
- `clean_footballdata(raw, season)`: checks the required columns (`Date`, `HomeTeam`,
  `AwayTeam`, `FTHG`, `FTAG`, `FTR`), drops unplayed fixtures (rows with no full-time score),
  normalises names, and sorts by `(date, home_team)`.
- `clean_spi(raw, known_teams=None)`: handles both published 538 layouts.
  1. A file with `league` and `season` columns: filter to `"Barclays Premier League"`.
  2. A file with only a numeric `league_id`: `_find_premier_league_id()` picks the league that
     contains at least 4 of 6 sentinel clubs *and* never has more than 24 distinct teams in a
     season. The size rule matters because the Champions League also contains big English clubs,
     but has 32 or more teams. The season is derived from the date (August onward).

  Team names are matched case-insensitively; any that cannot be matched are listed in
  `result.attrs["unmapped_teams"]` so a join gap is never silent. Duplicates on
  `(season, home_team, away_team)` are dropped, keeping the last.
- `clean_fpl_fixtures(fixtures_raw, teams_raw, season, known_teams=None)`: turns FPL JSON into
  the `fixtures` table. It maps FPL club ids to canonical names, skips games that have reached
  full time (`finished` or `finished_provisional`), parses
  kickoff times as UTC, and again reports unmapped teams.
- `clean_fpl_results(fixtures_raw, teams_raw, season, known_teams=None)`: the fast lane. Keeps
  only fixtures that have reached full time (`finished_provisional`, or `finished`) and have both
  scores, converts the kickoff to a **UK**
  date, derives `H`/`D`/`A`, and returns the same schema as `clean_footballdata`. Fixtures
  outside the season's 1 August to 31 July window are dropped, so a feed that has not rolled
  over to a new season cannot label old results with the new one.

### 4.5 `src/plpredict/storage.py`: DuckDB persistence

- `connect(path=None)`: opens the database (or `":memory:"` in tests), creates parent
  directories, ensures `matches` exists, and upgrades an older database that lacks the `source`
  and `ingested_at` columns.
- `upsert_matches(con, df)`: the idempotent primary-key upsert of football-data results, tagging
  them `source = 'football-data'`; it also deletes football-data rows for those seasons that the frame no longer contains, and
  any FPL row for the same pairing and season. Returns rows written.
- `merge_fpl_results(con)`: rebuilds the `source = 'fpl'` rows of `matches` from the
  `fpl_results` table, adding only pairings football-data does not have. Idempotent; returns the
  number of FPL rows now present.
- `load_matches(con)`: the whole `matches` table, sorted by `(date, home_team)`.
- `load_table_if_exists(con, name)`: returns a DataFrame, or `None` if the table does not exist
  (how optional tables like `spi_pl` and `fixtures` are read).
- `replace_table(con, name, df)`: replaces a table wholesale with a DataFrame.

### 4.6 `src/plpredict/checks.py`: data-quality gates

*In plain English: before trusting the data, run five sanity tests, the way a pilot runs a
pre-flight checklist.*

`run_all(con)` runs every check in `ALL_CHECKS` and returns `CheckResult` objects (`name`,
`problems`, `ok`). If any is not `ok`, `plpredict check` and `plpredict refresh` exit with code 1.

1. `check_result_matches_score`: the `H`/`D`/`A` letter agrees with the goals.
2. `check_impossible_values`: no negative goals, no team playing itself, no side with more
   than 15 goals.
3. `check_season_completeness`: each season has exactly 20 distinct clubs (counted across home
   *and* away fixtures) and at most 380 matches. More than 20 clubs is always a failure (usually
   a team-name alias bug). Fewer than 20 fails for every finished season, and for the latest
   season once it has at least `EARLY_SEASON_MATCHES` (30, about three matchweeks) in the
   database; before that the latest season is allowed to be incomplete, because some clubs
   have simply not played yet.
4. `check_duplicate_fixtures`: the same `(season, home_team, away_team)` never appears twice,
   which usually signals a team-name alias bug.
5. `check_source_agreement`: wherever football-data and the FPL feed both report a match, the
   scores are equal. A mismatch means one source has an error or a late correction. Passes
   when no FPL results have been loaded.

### 4.7 `src/plpredict/model.py`: the Dixon-Coles match model

- `MAX_GOALS = 10`: scorelines are modelled from 0-0 up to 10-10 (an 11 by 11 grid).
- `DixonColes` dataclass: `attack` and `defence` (dicts keyed by team), `home_adv`, `rho`,
  `half_life_days`, `n_matches`, `default_attack`, `default_defence`.
  - `expected_goals(home, away)` returns the two expected-goal numbers. Teams the model has
    never seen get the default (25th-percentile) rating.
  - `score_matrix(home, away, max_goals=10)` builds the grid of scoreline probabilities,
    applies the low-score correction, and normalises it to sum to 1.
  - `outcome_probs(home, away)` sums the grid into `(P(home win), P(draw), P(away win))`.
- `outcome_from_matrix(score_matrix)`: the summing step on its own.
- `fit(matches, as_of=None, half_life_days=365.0, ridge=1.0)`: learns the ratings. It uses only
  matches strictly before `as_of`, requires at least 50, and optimises with SciPy's `L-BFGS-B`.
  Details in [section 5](#5-statistical-model-time-decayed-dixon-coles).

### 4.8 `src/plpredict/simulate.py`: Monte Carlo season simulator

- `_seed_played_matches(...)`: adds the points and goals from matches already played to every
  simulated season.
- `simulate_season(model, played, teams, n_sims=10_000, seed=0)`: simulates every remaining
  fixture and returns a table with `exp_points`, `exp_position`, `p_title`, `p_top4`,
  `p_relegation`. The result also carries `attrs["fixtures_remaining"]`. See
  [section 6](#6-season-simulation-monte-carlo).

### 4.9 `src/plpredict/backtest.py`: grading, calibration and tuning

- `walk_forward(matches, season, refit_days=28, half_life_days=365.0, min_train_matches=380,
  ridge=1.0)`: predicts every match of a season using only earlier data, refitting every 28 days.
  Returns one row per match with `p_home`, `p_draw`, `p_away` and the actual `result`. Seasons
  without enough earlier matches return an empty table.
- `baseline_probs(matches, before)`: the league-wide home/draw/away frequencies before a date;
  the "climatology" baseline.
- `score(preds, p_cols)`: Brier, RPS and log loss for a set of predictions.
- `compare(preds, matches, spi=None)`: scores the model, the baseline and (where available) 538
  *on exactly the same matches*. `table.attrs["matched_to_538"]` records how many predictions
  had a 538 forecast.
- `calibration_bins(preds, p_cols, n_bins=10)`: reliability-diagram bins and the Expected
  Calibration Error.
- `early_season_mask(preds, n_matches=120)`: marks the first 120 matches (about 12 matchweeks)
  of each season, when small samples and promoted clubs cause the most overconfidence.
- `tune(...)`: the hyperparameter grid search. See [section 8](#8-hyperparameters--tuning).
- Private helpers: `_pooled_scores`, `_predict_seasons`, `_format_duration`, `_progress_line`.

### 4.10 `src/plpredict/dashboard.py`: the site builder

- `build_dashboard_data(con, season, n_sims=10_000, half_life_days=365.0, ridge=1.0,
  include_backtest=True)`: the orchestrator. Returns the dictionary that becomes `data.json`.
- `render_dashboard(data, out_dir="docs")`: copies `index.html`, `styles.css`, `app.js` and the
  `js/` module folder from `static/` into `out_dir` (the folder is replaced, so a deleted module
  cannot linger) and writes `data.json`. Returns the path of `index.html`.
- Private helpers, one per `data.json` section: `_current_standings`, `_remaining_fixtures`
  (attaches schedule dates), `_score_season_comparison`, `_compute_calibration`,
  `_backtest_summary`, `_build_track_record`, `_build_standings_rows`.

### 4.11 `src/plpredict/cli.py`: the command line

`main()` builds an `argparse` parser with six subcommands. Global options go **before** the
command: `plpredict --db other.duckdb -v refresh`.

| Command | Flags (defaults in brackets) |
| :--- | :--- |
| `refresh` | `--from-season` [2016], `--force`, `--with-spi`, `--no-fixtures`, `--no-fpl-results` |
| `check` | none |
| `backtest` | `--season` (required), `--refit-days` [28], `--half-life` [365], `--ridge` [1.0] |
| `simulate` | `--season` [current], `--sims` [10000], `--half-life` [365], `--ridge` [1.0] |
| `tune` | `--tune-seasons` [2018-2022], `--holdout-seasons` [2023-2025], `--ridges` [0.001,0.1,1,3,10,30], `--half-lives` [180,365,730], `--refit-days` [28], `--early-matches` [120], `--quiet` |
| `dashboard` | `--season` [current], `--out` [docs], `--sims` [10000], `--half-life` [365], `--ridge` [1.0], `--skip-backtest` |

Helpers: `current_season_start()` (August rolls the season over) and `parse_seasons()` (accepts
`2018-2022` or `2018,2020`). Each `cmd_*` function returns an exit code that becomes the
process exit code.

### 4.12 Project files outside the package

- `pyproject.toml`: package metadata and dependencies; defines the `plpredict` command; sets the
  `pytest` options (`testpaths`, and `pythonpath = ["."]` so tests can import each other) and
  `ruff` (line length 100).
- `.gitignore`: keeps `data/raw/`, `*.duckdb`, caches and `.venv/` out of Git.
- `README.md`: the front door; `DESIGN.md`: this file.

---

## 5. Statistical Model: Time-Decayed Dixon-Coles

### 5.1 Why model goals instead of classifying results?

A direct three-class classifier (Home / Draw / Away) only outputs result probabilities.
Modelling **goal counts** is better here for two reasons:

1. **Scoreline probabilities.** A goal model gives the whole distribution over scorelines, from
   which win, draw and loss probabilities fall out for free.
2. **Season simulation.** Simulating a season needs simulated goals, because the table is
   decided on points, then goal difference, then goals scored.

### 5.2 The equations (`model.py`)

*In plain English: every club gets an attack rating and a defence rating. Expected goals for a
match = home attack, minus away defence, plus a bonus for playing at home. The `exp` just keeps
the answer positive.*

Each team $i$ has two log-strength parameters:

- **Attack** $\alpha_i$: propensity to score (higher is better).
- **Defence** $\delta_i$: ability to prevent goals (higher is better).

For home team $h$ against away team $a$, the expected goals are:

$$\lambda_{ha} = \exp(\alpha_h - \delta_a + \gamma) \qquad \mu_{ha} = \exp(\alpha_a - \delta_h)$$

where $\gamma$ (`home_adv`) is the league-wide home advantage. Home goals are then Poisson with
mean $\lambda$ and away goals Poisson with mean $\mu$.

**Low-score correction.** Plain independent Poisson slightly underestimates `0-0` and `1-1` and
overestimates `1-0` and `0-1`. Following Dixon & Coles (1997), one parameter
$\rho \in [-0.3, 0.3]$ adjusts those four cells:

$$\tau(x, y) = \begin{cases} 1 - \lambda \mu \rho & (x, y) = (0, 0) \\ 1 + \lambda \rho & (x, y) = (0, 1) \\ 1 + \mu \rho & (x, y) = (1, 0) \\ 1 - \rho & (x, y) = (1, 1) \\ 1 & \text{otherwise} \end{cases}$$

The grid is multiplied by $\tau$ and renormalised. The fitted $\rho$ is negative (about $-0.06$
on the current data), which nudges `0-0` and `1-1` up.

### 5.3 A worked example

*These numbers come from the project's own `score_matrix`, with ratings chosen so that the
expected goals are easy to read.* Suppose the ratings give $\lambda = 1.80$ for the home side and
$\mu = 0.90$ for the away side, with $\gamma = 0.19$ and $\rho = -0.058$.

| Outcome | Probability |
| :--- | :---: |
| Home win | 58.0% |
| Draw | 24.2% |
| Away win | 17.9% |

(These differ from 100% only by rounding.) The most likely scorelines are `1-1` (11.5%),
`1-0` (11.5%), `2-0` (10.9%), `2-1` (9.8%) and `0-0` (7.4%). Without the correction, `0-0` would
be 6.7% and `1-1` 10.9%: that gap is what $\rho$ buys.

### 5.4 How the ratings are learned (`fit`)

1. **Select data.** Keep matches strictly before `as_of` (all of them by default). Fewer than 50
   raises an error.
2. **Weight by age.** A match $d$ days old gets weight $w = 0.5^{d/H}$, with half-life
   $H = 365$ days. Weights: today 1.0, six months ago 0.71, a year ago 0.5, two years 0.25,
   three years 0.125. Ratings track current form without throwing away history.
3. **Write down the likelihood.** For each match, the log-probability of the real scoreline
   under the model, multiplied by $w$ and summed.
4. **Subtract a penalty.** $\text{ridge} \times (\sum \alpha_i^2 + \sum \delta_i^2)$. See below.
5. **Optimise.** SciPy's `L-BFGS-B` finds the parameters that maximise the penalised, weighted
   likelihood. Starting point: all ratings 0 and $\gamma = 0.25$. $\rho$ is bounded to
   $[-0.3, 0.3]$. Gradients are estimated numerically, which is simple and fast enough here.
6. **Centre.** Attack and defence are shifted to average 0. Only *differences* between teams
   change the predictions, so this loses nothing and makes the numbers readable: 0.00 is a
   league-average team.

**Ridge penalty, in plain English.** Picture a rubber band pulling every rating toward 0
(average). A club with 300 matches of evidence barely feels it; a club with 12 matches gets
pulled hard toward average instead of being rated from a lucky or unlucky handful of games.
Bigger `ridge` means a stronger band. The penalty is not divided by the amount of data, so its
effect depends on how much (weighted) data there is: a longer half-life means more effective
data and a relatively weaker penalty.

**Promoted clubs.** A team with no earlier Premier League matches is not in the fitted ratings.
It is assigned the 25th-percentile attack and defence (`default_attack`, `default_defence`),
the idea being that promoted sides are usually among the weaker ones. Once it has played a few
matches it gets its own rating, shrunk by the ridge.

---

## 6. Season Simulation (Monte Carlo)

*In plain English: we cannot know how the season will end, so we play it out thousands of times
and count. If a club wins the league in 1,200 of 10,000 simulated seasons, we say its title
probability is 12%.*

`simulate_season` does this:

1. **Start from reality.** Every match already played is applied to all 10,000 simulated
   seasons, so each begins with the true points and goals.
2. **Find unplayed fixtures.** Every ordered `(home, away)` pair among the clubs that has not been
   played yet. (There are 380 pairs in a full season, so 380 minus matches played remain.)
3. **Draw a scoreline for each.** The model's scoreline grid is flattened into a cumulative
   distribution, and a random number picks a cell with `np.searchsorted` (inverse-CDF sampling).
   Each cell is a home-goals, away-goals pair, so goals scored and conceded are simulated, not
   just the result.
4. **Add up the points.** 3 for a win, 1 for a draw.
5. **Rank the table.** By points, then goal difference, then goals scored. A tiny random number
   breaks any remaining exact tie.
6. **Count.** Across the 10,000 seasons: share finishing 1st (`p_title`), 1st to 4th
   (`p_top4`), and 18th to 20th (`p_relegation`), plus the average points and position.

The random generator uses a fixed seed (`seed=0`), so the same data and settings always give the
same table.

**What it ignores.** Ratings stay fixed for the rest of the season (a team that collapses or
surges is not re-rated mid-simulation), matches are treated as independent, and ties are not
settled by head-to-head record. Together these make the probabilities a bit too confident about
the final order.

---

## 7. Evaluation Metrics

All of these are **lower is better**.

*In plain English: a good forecaster is both right and honest about uncertainty. Saying "90%
sure" and being wrong should cost far more than saying "50%" and being wrong.*

| Metric | What it measures |
| :--- | :--- |
| **Brier score** | Mean squared error across the (H, D, A) probability vector: $\frac{1}{N}\sum_i \sum_{k} (p_{ik} - o_{ik})^2$. Ranges from 0 (perfect) to 2 (worst). |
| **Ranked Probability Score (RPS)** | Like Brier, but it knows the outcomes are ordered Home > Draw > Away: probability placed *further* from the truth costs more. Predicting a home win when the away side wins is penalised more than predicting a draw. |
| **Log loss** | $-\frac{1}{N}\sum_i \log p_{i,\text{actual}}$: the negative log of the probability given to what really happened. Punishes confident mistakes very heavily. |
| **Expected Calibration Error (ECE)** | Group all predicted probabilities into 10 bins and compare each bin's average prediction with how often that outcome really happened; ECE is the weighted average gap. Low ECE means "when it says 60%, it happens about 60% of the time". |

**A worked example.** The forecast is Home 50%, Draw 30%, Away 20%:

| What actually happened | Brier | RPS | Log loss |
| :--- | :---: | :---: | :---: |
| Home win | 0.380 | 0.145 | 0.693 |
| Draw | 0.780 | 0.145 | 1.204 |
| Away win | 0.980 | 0.445 | 1.609 |

The away win hurts most on every measure, and RPS reflects that an away win is two steps from
the "home win" end of the scale.

**Baselines for context.** A forecaster who always says 1/3, 1/3, 1/3 scores Brier 0.667 and log
loss 1.099 whatever happens. The *climatology baseline* in this project uses the league's real
home/draw/away frequencies instead, and scores a little better (Brier about 0.63 to 0.66). A
model that cannot beat climatology is adding nothing beyond league-wide averages.

**Why walk-forward?** Testing on data the model already saw would flatter it. The backtest
refits every 28 days using only earlier matches, then predicts the next block, exactly as
forecasting in real life works. `test_walk_forward_never_uses_future_matches` guards this.

---

## 8. Hyperparameters & Tuning

### 8.1 The settings

| Setting | Default | Where it lives | Meaning |
| :--- | :---: | :--- | :--- |
| `ridge` | 1.0 | `model.fit` and friends | Strength of the pull toward average |
| `half_life_days` | 365 | same | How fast old matches fade |
| `refit_days` | 28 | `backtest.walk_forward` | How often the backtest refits |
| `min_train_matches` | 380 | `backtest.walk_forward` | Minimum history before predicting (about one season) |
| `n_sims` | 10,000 | `simulate_season`, CLI | Simulated seasons |
| `MAX_GOALS` | 10 | `model.py` | Largest goal count in the scoreline grid |
| `early_matches` | 120 | `backtest.tune`, CLI | Size of the "early season" subset |
| `EARLY_SEASON_MATCHES` | 30 | `checks.py` | Below this many matches, the latest season may still be missing clubs |

The current `ridge` and `half_life_days` were chosen with `plpredict tune` (tuned on seasons
2018 to 2022 and checked on holdout seasons 2023 to 2025).

### 8.2 What `plpredict tune` does

*In plain English: it tries many combinations of the two settings, scores each one, and shows
you which does best. The twist is that it scores the winners again on seasons it never used to
pick them. If a setting only looks good on the seasons it was chosen from, it is overfit, and
the holdout columns expose that.*

1. For every `(ridge, half_life)` pair in the grid, run the walk-forward backtest on each tune
   season and each holdout season.
2. Pool the predictions and compute RPS and log loss, overall and for the **early-season**
   subset (the first 120 matches of each season).
3. **Rank by `tune_rps` only.** Holdout results are reported but never used for ranking.
4. Add a climatology row for reference.

Output columns: `ridge`, `half_life_days`, `tune_rps`, `tune_log_loss`, `tune_early_rps`,
`tune_early_log_loss`, and the same four prefixed `holdout_`. Progress is printed to the error
stream, one line per finished setting, with a time-remaining estimate; `--quiet` turns it off.
Runtime grows with `len(ridges) x len(half_lives) x number of seasons`; try a small grid first.

**How to read the result.**

- Prefer a setting that does well on `holdout_rps` as well as `tune_rps`.
- Check the `*_early_*` columns: that is where an over-eager model shows its weakness.
- Be suspicious of a winner at the edge of the grid; extend the grid and re-run.
- Differences in the third decimal place are noise. Don't chase them.

### 8.3 Changing a default

The defaults are written out in several places rather than read from one constant. After
choosing new values:

1. Find every occurrence: `grep -rn "ridge\|half_life\|half-life" src/`.
2. Update the defaults in `model.py`, `backtest.py`, `dashboard.py` (three functions) and
   `cli.py` (the `backtest`, `simulate` and `dashboard` subcommands).
3. Update the hard-coded text in `static/index.html` that mentions the half-life and the 538
   season range.
4. Run `pytest`, then `plpredict dashboard`, and refresh the README backtest table.

(A single shared constant would remove this chore; it is on the wish list in
[section 13](#13-known-limitations--roadmap).)

---

## 9. The Dashboard Front End

*In plain English: the website is three plain files and a data file. The page loads, fetches
`data.json`, and draws everything in your browser. No server does any thinking.*

### 9.1 How it fits together

`static/index.html` holds the page skeleton: a header with the dark-mode toggle, four tab
buttons, and empty containers. `static/styles.css` styles it (the colours are CSS variables at the
top, with a separate set for dark mode). `static/app.js` is a short entry point: it fetches
`data.json`, then hands it to one small module per tab in `static/js/`. The charts are drawn as
inline SVG built from template strings, so there are no chart libraries to load, and there is
no build step: the browser loads the modules directly (`<script type="module">`).

Because the page uses `fetch` and ES modules, opening `index.html` by double-click will not work
in most browsers. Use `python -m http.server 8000 -d docs`.

**Escaping.** The page builds HTML from strings, so every value that comes from `data.json` (club
names, dates, labels) goes through `esc()` in `js/util.js` first. A club called
`<img onerror=...>` therefore shows up as text instead of running. A browser test proves it.

### 9.2 JavaScript module guide

| File | What it does |
| :--- | :--- |
| `app.js` | Entry point. `main()` starts the theme, tabs and tooltips, fetches `data.json`, then sets up each tab |
| `js/state.js` | The one shared `state` object: `data` (the parsed JSON), `sortKey`/`sortDir` (table sorting), `activeMetric` (Brier, RPS or log loss) and `fixturesView` (`club` or `schedule`) |
| `js/util.js` | `esc()` (HTML escaping), `fmtPct()` (shows `—`, `<1%` and `>99%` at the extremes), `heatStyle()` (heat-map cell colour), `fillClubSelect()`, `probBarHtml()` (the Home/Draw/Away bar) |
| `js/ui.js` | `initTheme()`, `applyTheme()` (light/dark toggle, saved in `localStorage` under `plpredict-theme`; works even if storage is blocked) and `initTabs()` |
| `js/tooltips.js` | `showTooltip()`, `positionTooltip()`, `hideTooltip()`, `initDataTips()`, `bindChartTips()` |
| `js/forecast.js` | Season Forecast: `renderSummary()`, `renderTable()`, `initTableSort()`, and `statBoxesHtml()` (also used by the track record) |
| `js/fixtures.js` | Remaining Matches: `initFixtures()`, `renderFixtures()`; by-club view or dated schedule (defaults to the schedule when any fixture has a date) |
| `js/track.js` | Track Record: `initTrackRecord()`, `renderTrackRecord()`; match-by-match scorecard with a club filter |
| `js/charts.js` | Backtest & Ratings: `initBacktest()` (metric switcher, season table and bar chart), the attack-versus-defence scatter and the calibration (reliability) diagram |

### 9.3 Changing the site

1. Edit the files in `src/plpredict/static/` (never `docs/`).
2. Run `plpredict dashboard`; this copies them to `docs/`.
3. Preview with `python -m http.server 8000 -d docs`.
4. Run `pytest tests/test_frontend.py` if you have the browser extra installed ([section 11](#11-testing-guide)).
5. Commit both `src/plpredict/static/` and `docs/`.

---

## 10. CI/CD Automation

`.github/workflows/refresh.yml` is a GitHub Actions workflow named `refresh-data`.

**Triggers:** every day at 06:00 UTC (the FPL feed has the previous day's results by then), manually from
the Actions tab (`workflow_dispatch`), and on every push to `main`.

**Steps** (all on `ubuntu-latest`, Python 3.12):

| # | Step | If it fails |
| :---: | :--- | :--- |
| 1 | Check out the repo, set up Python, install with `pip install -e '.[dev]'` | Dependency problem |
| 2 | `ruff check src tests` | Style or lint error; run it locally and fix |
| 3 | `pytest -q` | A test broke; nothing below runs |
| 4 | `plpredict refresh --with-spi` | Download problem or a data-quality check failed |
| 5 | `plpredict dashboard` | Build error |
| 6 | Commit and push `docs/` (only when not a push event, and only if something changed) | Permissions |
| 7 | Upload `data/plpredict.duckdb` as a workflow artifact | n/a |

Notes:

- The workflow has `contents: write` permission so it can push the refreshed `docs/`.
- Step 6 is skipped on push-triggered runs so the bot's own commit cannot trigger a loop.
- The runner starts with an empty `data/` folder, so every run downloads all seasons afresh. The
  538 file is not in Git either, so it must come from the mirrors; if every mirror fails, that
  run prints a warning, drops `spi_pl`, and the published backtest silently loses its 538
  comparison.
- To publish: **Settings, Pages, Deploy from a branch, `main`, `/docs`**.

---

## 11. Testing Guide

### 11.1 Philosophy

*In plain English: how do you test a forecasting model when you do not know the true answer? You
build a pretend league where you chose the answer, then check that the code finds it.*

Most model tests use **synthetic leagues** (`synthetic_league()` in `tests/test_model.py`): 20
fictional teams with known attack and defence strengths, and results drawn from exactly the
assumed Poisson process. Because the truth is known, the tests can assert real things: ratings
are recovered, predictions beat the baseline, the backtest never peeks at the future. The
pipeline tests use small hand-made DataFrames.

### 11.2 Running tests

```bash
pytest                              # everything (82 tests; 9 are browser tests, skipped if Playwright is missing)
pytest tests/test_model.py          # one file
pip install -e ".[browser]" && playwright install chromium   # one-off, enables the browser tests
pytest -k tune                      # tests whose name contains "tune"
pytest -x                           # stop at the first failure
pytest -W error::UserWarning        # treat warnings as failures
ruff check src tests                # lint
```

`pytest` and `python -m pytest` both work, because `pyproject.toml` sets `pythonpath = ["."]`.

### 11.3 What is covered

**`tests/test_pipeline.py` (24 tests): data in, data clean**

- Name aliases: `test_canonical_team_maps_aliases`.
- Football-data cleaning: `test_clean_footballdata_drops_unplayed_and_normalises`,
  `test_dates_parse_both_formats_without_swapping_day_and_month`,
  `test_clean_footballdata_rejects_missing_columns`.
- Storage: `test_upsert_is_idempotent`, `test_upsert_updates_corrected_score`.
- Quality checks: `test_checks_catch_inconsistent_result`, `test_checks_pass_on_clean_data`.
- Season completeness: `test_season_completeness_passes_in_the_opening_matchweek` (the regression
  for the old home-teams-only count), `test_season_completeness_allows_a_short_latest_season`,
  `test_season_completeness_flags_missing_clubs_once_the_season_is_underway`,
  `test_season_completeness_flags_an_incomplete_earlier_season`,
  `test_season_completeness_flags_too_many_clubs_even_early_in_a_season`,
  `test_season_completeness_passes_a_full_season_and_flags_an_extra_match`,
  `test_season_completeness_passes_on_an_empty_database`.
- 538 handling: `test_clean_spi_filters_to_premier_league`,
  `test_clean_spi_finds_premier_league_by_league_id_and_derives_season`,
  `test_clean_spi_season_boundary_is_august`,
  `test_clean_spi_does_not_mistake_champions_league_for_premier_league`,
  `test_clean_spi_picks_the_domestic_league_when_both_are_present`,
  `test_clean_spi_raises_when_no_premier_league_present`.
- FPL schedule: `test_clean_fpl_fixtures_maps_teams_and_drops_finished`.
- CLI: `test_parse_seasons_accepts_ranges_lists_and_empty`,
  `test_cmd_run_executes_all_steps_and_stops_on_failure`.

**`tests/test_fpl_results.py` (25 tests): the FPL fast lane**

- Cleaning: matches at full time with scores are kept (including those FPL has not yet flipped
  to `finished`, but not live ones), the schedule cleaner leaves them out, names are mapped and unmapped clubs
  reported, the date is the UK date (a 23:30 UTC August kickoff lands on the next day), fixtures
  outside the season window are ignored, and an empty result still loads.
- Storage: an old database is migrated, `upsert_matches` tags its rows, `merge_fpl_results`
  adds only missing pairings, is idempotent, picks up FPL corrections and never overwrites a
  football-data row, and football-data replaces an FPL row even when the dates differ.
- A club the two sources name differently (`Coventry` vs `Coventry City`) is one club, so
  nothing is wrongly left provisional.
- `check_source_agreement` passes with no FPL table, passes on equal scores, flags a mismatch
  and ignores FPL-only rows.
- Reloading a season drops rows the source no longer reports (a renamed club) but leaves other
  seasons and FPL rows alone.
- `refresh` end to end with mocked downloads: FPL-only matches are added, a score disagreement
  fails the gate, `--no-fpl-results` skips the lane, and an unreachable feed does not fail the run.

**`tests/test_frontend.py` (9 tests): the website in a real browser**

Builds the actual site from a synthetic league, serves it on a free local port and drives it
with headless Chromium (Playwright). They skip themselves when Playwright or Chromium is not
installed, and CI installs both.

- The built site's `js/` folder contains the modules, and the page loads with no console or page
  errors and 20 clubs in the table.
- The forecast table sorts by club name and reverses; all four tabs switch panels.
- Remaining Matches filters by club and switches between schedule and by-club views.
- Track Record lists every scored match and filters by club.
- Backtest & Ratings draws all three charts (20 clubs in the scatter) and the metric pills
  change the table.
- The dark-mode toggle switches and relabels.
- **Escaping:** the data is served with a club named `<img src=x onerror=...>`; the test checks
  it shows as text on every tab and in every chart tooltip, and that no script ran.

**`tests/test_model.py` (22 tests): the model, simulation and backtest**

- Model: ratings and home advantage are recovered
  (`test_fit_recovers_true_strengths`, `test_fit_recovers_home_advantage`), ratings are centred,
  the score grid is a proper distribution, stronger sides are favoured, unknown teams get the
  default rating, `as_of` is respected, too little data raises
  (`test_fit_needs_enough_data`), and larger ridge shrinks ratings
  (`test_larger_ridge_shrinks_ratings_towards_average`).
- Simulation: probabilities sum correctly (title 1, top four 4, relegation 3), stronger teams
  win more titles, a finished season is deterministic.
- Backtest: beats climatology on synthetic data, and **never uses future matches**
  (`test_walk_forward_never_uses_future_matches`). 538 comparison joins on season and teams and
  reports partial overlap. Metrics are exact in the perfect and worst cases.
- Tuning: `test_early_season_mask_takes_first_n_matches_of_each_season`,
  `test_tune_ranks_on_tune_seasons_and_reports_holdout`, `test_tune_with_no_holdout_still_works`,
  `test_tune_reports_progress_for_every_setting`, `test_format_duration`.

**`tests/test_dashboard.py` (2 tests): the site builder**

- `test_calibration_bins`: bin counts and ECE range.
- `test_build_and_render_dashboard`: builds `data.json` end to end on an in-memory database
  (including a one-row fixtures table with a date) and checks the files are written.

### 11.4 Writing a new test

Reuse `synthetic_league()` for anything involving results (import it with
`from tests.test_model import synthetic_league`), use `storage.connect(":memory:")` for a
throwaway database, and give the test a name that states the behaviour it protects.

---

## 12. Dashboard Variable Glossary

### Summary strip and model parameters

| Variable | Meaning |
| :--- | :--- |
| **Matches Played** | Completed fixtures this season out of the season's total (380 in a full season) |
| **Title Favourite** | Club with the highest simulated `WIN LEAGUE` probability |
| **Home Advantage** | Fitted `home_adv` ($\gamma$), in log-goals; $\exp(\gamma)$ is roughly the multiplier on home scoring |
| **Dixon-Coles rho** | Low-score correction ($\rho$) applied to `0-0`, `1-0`, `0-1`, `1-1` |

### Season Forecast table

| Column | Meaning |
| :--- | :--- |
| **MP / GD / PTS** | Real matches played, goal difference and points so far |
| **ATT** | Fitted attack rating ($\alpha_i$). Positive is above-average scoring; 0.00 is league average |
| **DEF** | Fitted defence rating ($\delta_i$). Positive means concedes fewer goals than average |
| **PROJ. PTS** | Mean final points over the 10,000 simulations (`exp_points`) |
| **WIN LEAGUE** | Share of simulations finishing 1st (`p_title`) |
| **TOP 4** | Share finishing 1st to 4th (`p_top4`) |
| **RELEGATE** | Share finishing 18th to 20th (`p_relegation`) |

### Remaining Matches and Track Record

| Variable | Meaning |
| :--- | :--- |
| **xG** (e.g. `1.84 - 0.92 xG`) | The model's expected goals ($\lambda$, $\mu$) for home and away. This is the model's own number, not a shot-based xG |
| **MW / date** | FPL matchweek and date, shown when a schedule is loaded |
| **Pre-Match Probs (H / D / A)** | Stacked bar of Home win, Draw, Away win percentages |
| **Pick / Hit** | The model's most likely outcome, and whether it matched the real result |

### Backtest and Ratings tab

| Variable | Meaning |
| :--- | :--- |
| **Brier / RPS / Log loss** | The three accuracy scores from [section 7](#7-evaluation-metrics); lower is better |
| **Climatology** | The "league-wide frequencies" baseline |
| **538 SPI** | FiveThirtyEight's archived forecast, shown only for seasons it covers |
| **Reliability diagram** | Predicted probability (x) against how often it happened (y); the diagonal is perfect |
| **ECE** | Average gap between the curve and the diagonal |

---

## 13. Known Limitations & Roadmap

### Modelling

1. **Goals-only ratings.** No xG, injuries, transfers or squad values, which 538's SPI used.
   Expect it to stay behind SPI; the backtest measures the gap.
2. **Promoted-team prior.** New clubs start at the 25th-percentile Premier League rating rather
   than a Championship-based estimate.
3. **Fixed ratings in simulation.** Ratings are not updated as simulated results accumulate, and
   matches are independent, so title and relegation odds are slightly overconfident.
4. **Tie-breaks.** Points, goal difference, goals scored, then a coin flip. No head-to-head.

### Data and pipeline

5. **538 data is a mirror, and ends in 2022/23.** The `fivethirtyeight/data` repository only
   links to the CSVs. Later seasons are compared with climatology only.
6. **Scheduled runs depend on the network for optional data.** If the 538 mirrors or the FPL API
   are down during a run, that run's published `data.json` lacks the 538 comparison or the
   fixture dates, with only a warning in the log.
7. **Hyperparameters are repeated in several files** ([section 8.3](#83-changing-a-default)),
   and `index.html` hard-codes the half-life and the 538 season range in its text. One constant
   would be safer. A leftover `1e-3` ridge in the climatology branch of `backtest.tune` is
   harmless (the baseline does not depend on it) but is stale.
8. **FPL results are an unofficial feed.** Its `finished` flag lags: FPL sets it only after the
   bonus points are checked, which can be a day after the whistle, so the pipeline trusts
   `finished_provisional` (full time) instead and the log counts how many matches are still
   awaiting the final flag. The FPL API is public but undocumented, so Premier
   League could change it without notice. The pipeline treats it as optional (a failure only
   prints a warning), and FPL rows are provisional by design: football-data replaces them, and
   `check_source_agreement` fails the run if the scores differ. Only date, teams and score come
   from FPL, so features that need more (odds, shots) still wait for football-data.

### Roadmap

- **Data-engineering upgrade.** Explicit Bronze / Silver / Gold layers in DuckDB (raw audit
  tables, SQL marts for standings, ratings and predictions), a `pipeline_runs` table recording
  row counts, checksums and check status, and typed schema contracts.
- **Model improvements.** A Championship (`E1`) promoted-team prior and xG from FBref or
  Understat, each validated in the walk-forward backtest before adoption.
- **Done so far:** real backtest, static dashboard, calibration and track record, design doc,
  automated Pages refresh, upcoming fixture dates, tuning with holdout seasons, fresher results from the FPL feed.

---

## 14. Cookbook: How Do I...?

**...run everything on a fresh machine?**
`git clone`, create and activate a virtual environment, `pip install -e ".[dev]"`, `pytest`,
`plpredict refresh --with-spi`, `plpredict dashboard`, then
`python -m http.server 8000 -d docs`. Exact commands per operating system are in the README.

**...start over with clean data?**
Delete the `data/` folder and run `plpredict refresh --with-spi`.

**...add a team-name alias?**
If `refresh` prints `teams not matched to results data: [...]`, add an entry to
`CANONICAL_ALIASES` in `clean.py` (`"Source Name": "Canonical Name"`) and re-run `refresh`.
Add a line to `test_canonical_team_maps_aliases` to lock it in.

**...change a default setting?** See [section 8.3](#83-changing-a-default).

**...add a column to the forecast table?**
1. Compute it in `dashboard._build_standings_rows` so it lands in `data.json`.
2. Add a `<th data-sort="your_key">` in `static/index.html`.
3. Add the cell in `renderTable()` in `static/js/forecast.js`.
4. Run `plpredict dashboard` and preview.

**...add a data-quality check?**
Write `check_something(con) -> CheckResult` in `checks.py` (return a list of readable problem
strings), add it to `ALL_CHECKS`, and add a test that makes it fail on bad data and pass on
good data.

**...add a new data source?**
Add the URL to `config.py`, a loader to `ingest.py` using `cached_download`, a cleaner to
`clean.py` that returns canonical names, and store it with `replace_table` (or a new upsert).
Make it fail soft in `cmd_refresh` if it is optional, and add a test using a small fixture.

**...forecast another league?**
Not without changes. The code assumes `E0`, 20 teams and 380 matches in several places
(`config.py`, `checks.py`, `simulate.py`, the dashboard text). Treat it as a project, not a
setting.

**...query the data myself?**
See [section 3.4](#34-looking-inside-the-database).

**...see just one season's accuracy?**
`plpredict backtest --season 2024`.

**...rebuild the dashboard quickly?**
`plpredict dashboard --skip-backtest` skips the slow walk-forward step (the backtest and
calibration tabs will be empty).

---

## 15. Troubleshooting

| Symptom | Likely cause | Fix |
| :--- | :--- | :--- |
| `bash: .venvScriptsactivate: No such file or directory` | In bash (including Git Bash), `\` is an escape character | Use `source .venv/Scripts/activate` |
| PowerShell says running scripts is disabled | Execution policy | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then retry |
| `plpredict: command not found` | Virtual environment not active, or not installed | Activate `.venv`, then `pip install -e ".[dev]"` |
| `ModuleNotFoundError: No module named 'tests'` | `pythonpath = ["."]` missing from `pyproject.toml` | Add it under `[tool.pytest.ini_options]` |
| `season 20XX: FAILED (...)` during refresh | Network error or the source changed | Re-run; cached seasons are reused. A current-season failure exits 1 |
| `spi_pl: SKIPPED (...)` | 538 file missing, partial, or all mirrors blocked | Save a full `spi_matches.csv` as `data/raw/spi_matches.csv` and re-run |
| `spi_pl: teams not matched to results data` | Names the alias map does not know | Add aliases ([cookbook](#14-cookbook-how-do-i)) |
| `no overlap between model predictions and 538 forecasts` | The 538 file does not cover that season | Expected for 2023/24 onward; the CLI falls back to climatology only |
| `[FAIL] season_completeness` with `N clubs after M matches` or `N clubs (expected 20)` | A finished season is missing clubs (a truncated download), or a name variant created an extra club (more than 20) | Re-run `plpredict refresh --force`; for extra clubs, look for `teams not matched` in the output and add an alias ([cookbook](#14-cookbook-how-do-i)) |
| `[FAIL] source_agreement` | football-data and the FPL feed disagree on a score (a late correction or a data error) | Read the printed match; re-run `plpredict refresh --force` to pull both again, or `--no-fpl-results` to use football-data only |
| `fpl feed: SKIPPED (...)` or `fpl results: SKIPPED (...)` | FPL API unreachable or its format changed | Harmless: the run uses football-data alone. Re-run later |
| Dashboard page is blank or stuck on "Loading" | Opened `index.html` directly, so `fetch` was blocked | Serve it: `python -m http.server 8000 -d docs` |
| Remaining Matches shows no dates | `fixtures` table empty (FPL unreachable, `--no-fixtures`, or `refresh` not run before `dashboard`) | Run `plpredict refresh`, check for a `fixtures:` line, then rebuild the dashboard |
| My edits to `docs/app.js` vanished | `docs/` is generated | Edit `src/plpredict/static/` instead |
| Page stuck on "Loading" and the browser console says a module script was blocked (MIME type `text/plain`) | Some Windows installs map `.js` files to `text/plain`, which `python -m http.server` then serves | Set the Windows registry value `HKEY_CLASSES_ROOT\.js` > `Content Type` to `text/javascript`, or use another static server; GitHub Pages is unaffected |
| Browser tests are all skipped | Playwright or Chromium not installed | `pip install -e ".[browser]"` then `playwright install chromium` |
| `plpredict tune` seems frozen | Large grid; progress prints per finished setting | Try `--ridges 0.001,1,10 --half-lives 365` |
| `Could not set lock on file` | Another process has the DuckDB file open | Close the notebook or other terminal |
| `ruff` fails in CI | Lint error | `ruff check src tests`, fix, or `ruff check --fix` |
| Date `UserWarning` from pandas | Old code relied on date guessing | Already fixed by `parse_footballdata_dates`; update `clean.py` |

---

## 16. Plain-English Glossary

| Term | Meaning |
| :--- | :--- |
| **Attack / Defence rating** | A club's scoring and goal-preventing strength, in log-goals; 0 is average |
| **Backtest** | Replaying the past to see how the model *would have* done |
| **Bronze / Silver / Gold** | Data layers: raw (bronze), cleaned (silver), ready-to-publish (gold) |
| **Brier score** | Squared-error accuracy score for probability forecasts |
| **Calibration** | Whether stated probabilities match reality ("60%" happens 60% of the time) |
| **CI/CD** | Automation that tests and publishes code on every change or schedule |
| **Climatology baseline** | The naive forecast: league-wide home/draw/away frequencies |
| **Dixon-Coles** | A football goals model with a fix for low scorelines |
| **DuckDB** | A small database that lives in one file and needs no server |
| **ECE** | Expected Calibration Error: average calibration gap |
| **Half-life** | The time after which a match counts half as much |
| **Holdout seasons** | Seasons kept aside to check a setting was not just lucky |
| **Home advantage ($\gamma$)** | Extra expected goals for the home side, in log-goals |
| **Hyperparameter** | A setting you choose (ridge, half-life) rather than one the model learns |
| **Idempotent** | Safe to run twice: the second run changes nothing |
| **Inverse-CDF sampling** | Turning a random number into a random outcome using a cumulative distribution |
| **Log loss** | Score that punishes confident wrong forecasts heavily |
| **Matchweek / gameweek** | One round of fixtures |
| **Monte Carlo** | Estimating odds by simulating many random trials |
| **Overfitting** | Fitting noise so well that it fails on new data |
| **Poisson distribution** | A standard model for counts of rare events, such as goals |
| **Primary key** | The column(s) that uniquely identify a database row |
| **RPS** | Ranked Probability Score: like Brier, but for ordered outcomes |
| **Ridge (L2) penalty** | A rubber band pulling ratings toward average, to avoid extreme values |
| **SPI** | FiveThirtyEight's Soccer Power Index; their rating and forecast system |
| **Synthetic league** | A made-up league with known strengths, used to test code |
| **Upsert** | Insert a row, or update it if it already exists |
| **Walk-forward** | Predict a block of matches using only earlier data, then roll forward |
| **xG (expected goals)** | Goals a team is expected to score; in `plpredict` it is the model's $\lambda$ or $\mu$ |
