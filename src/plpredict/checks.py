"""Data-quality checks. Each check returns a list of human-readable problems."""

from __future__ import annotations

from dataclasses import dataclass

import duckdb


@dataclass
class CheckResult:
    name: str
    problems: list[str]

    @property
    def ok(self) -> bool:
        return not self.problems


def _rows(con: duckdb.DuckDBPyConnection, sql: str) -> list[tuple]:
    return con.execute(sql).fetchall()


def check_result_matches_score(con) -> CheckResult:
    rows = _rows(
        con,
        """
        SELECT date, home_team, away_team, home_goals, away_goals, result FROM matches
        WHERE result <> CASE WHEN home_goals > away_goals THEN 'H'
                             WHEN home_goals < away_goals THEN 'A' ELSE 'D' END
        """,
    )
    return CheckResult("result_matches_score", [f"inconsistent result: {r}" for r in rows])


def check_impossible_values(con) -> CheckResult:
    rows = _rows(
        con,
        "SELECT date, home_team, away_team, home_goals, away_goals FROM matches "
        "WHERE home_goals < 0 OR away_goals < 0 OR home_goals > 15 OR away_goals > 15 "
        "OR home_team = away_team",
    )
    return CheckResult("impossible_values", [f"bad row: {r}" for r in rows])


def check_season_completeness(con, teams_per_season: int = 20) -> CheckResult:
    """A finished Premier League season has 380 matches; flag seasons with bad team counts."""
    problems = []
    for season, n_teams, n_matches in _rows(
        con,
        "SELECT season, COUNT(DISTINCT home_team), COUNT(*) FROM matches GROUP BY season ORDER BY 1",
    ):
        if n_teams != teams_per_season:
            problems.append(f"season {season}: {n_teams} teams (expected {teams_per_season})")
        if n_matches > 380:
            problems.append(f"season {season}: {n_matches} matches (max 380)")
    return CheckResult("season_completeness", problems)


def check_duplicate_fixtures(con) -> CheckResult:
    """Same pairing twice in a season = likely a name-mapping bug."""
    rows = _rows(
        con,
        "SELECT season, home_team, away_team, COUNT(*) FROM matches "
        "GROUP BY 1, 2, 3 HAVING COUNT(*) > 1",
    )
    return CheckResult("duplicate_fixtures", [f"duplicate: {r}" for r in rows])


ALL_CHECKS = [
    check_result_matches_score,
    check_impossible_values,
    check_season_completeness,
    check_duplicate_fixtures,
]


def run_all(con) -> list[CheckResult]:
    return [check(con) for check in ALL_CHECKS]
