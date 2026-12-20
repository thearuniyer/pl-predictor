"""Central configuration: paths, source URLs, season helpers."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
DB_PATH = DATA_DIR / "plpredict.duckdb"

# football-data.co.uk publishes one CSV per season per division. E0 = Premier League.
FOOTBALL_DATA_URL = "https://www.football-data.co.uk/mmz4281/{code}/E0.csv"

# Archived FiveThirtyEight SPI data (2016 onward), used as a backtest benchmark.
# NOTE: the fivethirtyeight/data GitHub repo only links to these files, it does not store them.
# None of these mirrors could be verified from the build sandbox (network allowlist), so the
# loader tries each in order. Fallback: download the CSV yourself and save it as
# data/raw/spi_matches.csv; the loader uses that file when present.
SPI_ARCHIVE_URLS = [
    "https://projects.fivethirtyeight.com/soccer-api/club/spi_matches.csv",
    "https://datahub.io/fivethirtyeight/soccer-spi/_r/-/data/spi_matches.csv",
    "https://web.archive.org/web/2023id_/https://projects.fivethirtyeight.com/soccer-api/club/spi_matches.csv",
]

SPI_PREMIER_LEAGUE = "Barclays Premier League"

# Public Fantasy Premier League API (no key required) for upcoming fixture dates & gameweeks.
FPL_BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FPL_FIXTURES_URL = "https://fantasy.premierleague.com/api/fixtures/"


def season_code(start_year: int) -> str:
    """2025 -> '2526' (football-data.co.uk season folder name)."""
    start_digits = start_year % 100
    end_digits = (start_year + 1) % 100
    return f"{start_digits:02d}{end_digits:02d}"
