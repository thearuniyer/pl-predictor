"""DuckDB storage with explicit layers.

raw_*       : loaded as-is from sources (bronze)
matches     : cleaned, canonical-name results (silver). Each row records its `source`.
fpl_results : finished matches reported by the FPL feed (silver, fresher but provisional)
spi_pl      : archived 538 forecasts for the Premier League (silver, benchmark)
"""

from __future__ import annotations

import datetime as dt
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
    source VARCHAR DEFAULT 'football-data',
    ingested_at TIMESTAMP,
    PRIMARY KEY (date, home_team, away_team)
);
"""

SOURCE_FOOTBALL_DATA = "football-data"
SOURCE_FPL = "fpl"

_MATCH_FIELDS = "date, season, home_team, away_team, home_goals, away_goals, result"


def connect(path: Path | str | None = None) -> duckdb.DuckDBPyConnection:
    database_target = str(path or config.DB_PATH)
    is_in_memory = database_target == ":memory:"
    if not is_in_memory:
        Path(database_target).parent.mkdir(parents=True, exist_ok=True)

    connection = duckdb.connect(database_target)
    connection.execute(SCHEMA)
    _migrate_matches(connection)
    return connection


def _column_names(con: duckdb.DuckDBPyConnection, table: str) -> set[str]:
    rows = con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = ?", [table]
    ).fetchall()
    return {row[0] for row in rows}


def _table_exists(con: duckdb.DuckDBPyConnection, table: str) -> bool:
    # fetchall (not fetchone) so no half-read result is left open on the connection.
    rows = con.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?", [table]
    ).fetchall()
    return rows[0][0] > 0


def _migrate_matches(con: duckdb.DuckDBPyConnection) -> None:
    """Add the source columns to a database created before they existed."""
    existing_columns = _column_names(con, "matches")
    if "source" not in existing_columns:
        con.execute(
            f"ALTER TABLE matches ADD COLUMN source VARCHAR DEFAULT '{SOURCE_FOOTBALL_DATA}'"
        )
    if "ingested_at" not in existing_columns:
        con.execute("ALTER TABLE matches ADD COLUMN ingested_at TIMESTAMP")


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _write_football_data_rows(con: duckdb.DuckDBPyConnection) -> None:
    """Insert the registered `incoming` rows, updating any match that already exists."""
    con.execute(
        f"""
        INSERT INTO matches ({_MATCH_FIELDS}, source, ingested_at)
        SELECT {_MATCH_FIELDS}, ?, ? FROM incoming
        ON CONFLICT (date, home_team, away_team) DO UPDATE SET
            season = excluded.season,
            home_goals = excluded.home_goals,
            away_goals = excluded.away_goals,
            result = excluded.result,
            source = excluded.source,
            ingested_at = excluded.ingested_at
        """,
        [SOURCE_FOOTBALL_DATA, _utc_now()],
    )


def _delete_football_data_rows_missing_from_incoming(con: duckdb.DuckDBPyConnection) -> None:
    """Drop football-data rows that the new load no longer reports for the seasons it covers.

    Each load is a full copy of its seasons. Without this, a renamed club or a rescheduled
    match would leave its old row behind and the season would end up with duplicates.
    """
    con.execute(
        f"""
        DELETE FROM matches
        WHERE COALESCE(source, '{SOURCE_FOOTBALL_DATA}') <> '{SOURCE_FPL}'
          AND season IN (SELECT DISTINCT season FROM incoming)
          AND NOT EXISTS (
            SELECT 1 FROM incoming AS i
            WHERE i.date = matches.date AND i.home_team = matches.home_team
              AND i.away_team = matches.away_team)
        """
    )


def _delete_fpl_rows_that_football_data_now_covers(con: duckdb.DuckDBPyConnection) -> None:
    """football-data is authoritative, so its row replaces the provisional FPL row.

    Matched on season and pairing, not date, because the two sources can disagree on the date.
    """
    con.execute(
        f"""
        DELETE FROM matches
        WHERE source = '{SOURCE_FPL}' AND EXISTS (
            SELECT 1 FROM matches AS other
            WHERE COALESCE(other.source, '{SOURCE_FOOTBALL_DATA}') <> '{SOURCE_FPL}'
              AND other.season = matches.season
              AND other.home_team = matches.home_team
              AND other.away_team = matches.away_team)
        """
    )


def upsert_matches(con: duckdb.DuckDBPyConnection, df: pd.DataFrame) -> int:
    """Idempotent load of football-data.co.uk results: re-running never duplicates rows.

    The frame is treated as the complete picture of every season it contains: matching rows are
    updated, and earlier football-data rows for those seasons that it no longer contains are
    removed. Any provisional FPL row for the same pairing in the same season is removed too.
    Returns rows written.
    """
    if df.empty:
        return 0

    con.register("incoming", df)
    _write_football_data_rows(con)
    _delete_football_data_rows_missing_from_incoming(con)
    con.unregister("incoming")
    _delete_fpl_rows_that_football_data_now_covers(con)
    return len(df)


def _rebuild_fpl_rows(con: duckdb.DuckDBPyConnection) -> None:
    """Replace every FPL-sourced match with the pairings football-data does not have yet."""
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(f"DELETE FROM matches WHERE source = '{SOURCE_FPL}'")
        con.execute(
            f"""
            INSERT INTO matches ({_MATCH_FIELDS}, source, ingested_at)
            SELECT {_MATCH_FIELDS}, '{SOURCE_FPL}', ? FROM fpl_results AS f
            WHERE NOT EXISTS (
                SELECT 1 FROM matches AS m
                WHERE m.season = f.season AND m.home_team = f.home_team
                  AND m.away_team = f.away_team)
            """,
            [_utc_now()],
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def merge_fpl_results(con: duckdb.DuckDBPyConnection) -> int:
    """Rebuild the FPL-sourced rows of `matches` from the `fpl_results` table.

    Only pairings that football-data does not have yet are added, and they are tagged
    source='fpl'. Rebuilding from scratch each time makes this idempotent and means an FPL
    correction is picked up. Returns the number of FPL-sourced rows now in `matches`.
    """
    if not _table_exists(con, "fpl_results"):
        return 0

    _rebuild_fpl_rows(con)
    rows = con.execute(
        f"SELECT COUNT(*) FROM matches WHERE source = '{SOURCE_FPL}'"
    ).fetchall()
    return rows[0][0]


def load_matches(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """All matches in date order (home team breaks ties, so the order is repeatable)."""
    return con.execute("SELECT * FROM matches ORDER BY date, home_team").df()


def load_table_if_exists(con: duckdb.DuckDBPyConnection, name: str) -> pd.DataFrame | None:
    if not _table_exists(con, name):
        return None
    return con.execute(f"SELECT * FROM {name}").df()


def replace_table(con: duckdb.DuckDBPyConnection, name: str, df: pd.DataFrame) -> int:
    con.register("incoming", df)
    con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM incoming")
    con.unregister("incoming")
    return len(df)
