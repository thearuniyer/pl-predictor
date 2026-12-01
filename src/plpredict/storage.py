"""DuckDB storage with explicit layers.

raw_*   : loaded as-is from sources (bronze)
matches : cleaned, canonical-name results (silver)
spi_pl  : archived 538 forecasts for the Premier League (silver, benchmark)
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    date DATE NOT NULL,
    season INTEGER NOT NULL,
    home_team VARCHAR NOT NULL,
    away_team VARCHAR NOT NULL,
    home_goals INTEGER NOT NULL,
    away_goals INTEGER NOT NULL,
    result VARCHAR NOT NULL,
    PRIMARY KEY (date, home_team, away_team)
);
"""


def connect(path: Path | str | None = None) -> duckdb.DuckDBPyConnection:
    target = str(path or config.DB_PATH)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(target)
    con.execute(SCHEMA)
    return con


def upsert_matches(con: duckdb.DuckDBPyConnection, df: pd.DataFrame) -> int:
    """Idempotent load: re-running never duplicates rows. Returns rows written."""
    if df.empty:
        return 0
    con.register("incoming", df)
    con.execute(
        """
        INSERT INTO matches
        SELECT * FROM incoming
        ON CONFLICT (date, home_team, away_team) DO UPDATE SET
            season = excluded.season,
            home_goals = excluded.home_goals,
            away_goals = excluded.away_goals,
            result = excluded.result
        """
    )
    con.unregister("incoming")
    return len(df)


def load_matches(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    return con.execute("SELECT * FROM matches ORDER BY date, home_team").df()


def load_table_if_exists(con: duckdb.DuckDBPyConnection, name: str) -> pd.DataFrame | None:
    exists = con.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?", [name]
    ).fetchone()[0]
    return con.execute(f"SELECT * FROM {name}").df() if exists else None


def replace_table(con: duckdb.DuckDBPyConnection, name: str, df: pd.DataFrame) -> int:
    con.register("incoming", df)
    con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM incoming")
    con.unregister("incoming")
    return len(df)
