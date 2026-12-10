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


# A new season is "in progress" until this many matches are in the database (about three
# matchweeks of 10). Before that, some clubs may simply not have played yet.
EARLY_SEASON_MATCHES = 30


def check_season_completeness(
    con,
    teams_per_season: int = 20,
    early_season_matches: int = EARLY_SEASON_MATCHES,
) -> CheckResult:
    """Each season must have exactly `teams_per_season` distinct clubs (home or away) and at
    most 380 matches.

    Clubs are counted across both home and away fixtures. Counting only home teams wrongly
    failed in the opening weeks of a season, before every club had hosted a match.

    More than 20 clubs is always a problem (usually a team-name alias bug). Fewer than 20 is
    a problem for every finished season, and for the latest season once it has at least
    `early_season_matches` matches; before that, the latest season is allowed to be incomplete.
    """
    rows = _rows(
        con,
        """
        WITH clubs AS (
            SELECT season, home_team AS team FROM matches
            UNION
            SELECT season, away_team AS team FROM matches
        ),
        sizes AS (
            SELECT season, COUNT(*) AS n_matches FROM matches GROUP BY season
        )
        SELECT sizes.season, sizes.n_matches, COUNT(clubs.team) AS n_clubs
        FROM sizes JOIN clubs USING (season)
        GROUP BY sizes.season, sizes.n_matches
        ORDER BY sizes.season
        """,
    )
    latest = max((season for season, _, _ in rows), default=None)
    problems = []
    for season, n_matches, n_clubs in rows:
        in_progress = season == latest and n_matches < early_season_matches
        if n_clubs > teams_per_season:
            problems.append(
                f"season {season}: {n_clubs} clubs (expected {teams_per_season}); "
                "check for a team-name alias problem"
            )
        elif n_clubs < teams_per_season and not in_progress:
            problems.append(
                f"season {season}: {n_clubs} clubs after {n_matches} matches "
                f"(expected {teams_per_season})"
            )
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
