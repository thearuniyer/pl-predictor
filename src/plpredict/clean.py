"""Team-name normalisation and cleaning for the raw layers.

Different sources spell clubs differently ("Man United" vs "Manchester United").
Every source is mapped to one canonical name so tables can be joined.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd

CANONICAL_ALIASES: dict[str, str] = {
    "Man United": "Manchester United",
    "Man Utd": "Manchester United",
    "Man City": "Manchester City",
    "Spurs": "Tottenham Hotspur",
    "Tottenham": "Tottenham Hotspur",
    "Newcastle": "Newcastle United",
    "Wolves": "Wolverhampton Wanderers",
    "Wolverhampton": "Wolverhampton Wanderers",
    "Nott'm Forest": "Nottingham Forest",
    "Nottm Forest": "Nottingham Forest",
    "West Ham": "West Ham United",
    "Brighton": "Brighton and Hove Albion",
    "Brighton & Hove Albion": "Brighton and Hove Albion",
    "Leeds": "Leeds United",
    "Leicester": "Leicester City",
    "Norwich": "Norwich City",
    "West Brom": "West Bromwich Albion",
    "Sheffield United": "Sheffield United",
    "Sheffield Utd": "Sheffield United",
    "Huddersfield": "Huddersfield Town",
    "Cardiff": "Cardiff City",
    "Swansea": "Swansea City",
    "Stoke": "Stoke City",
    "Hull": "Hull City",
    "Bournemouth": "AFC Bournemouth",
    "Luton": "Luton Town",
    "Ipswich": "Ipswich Town",
    "Coventry": "Coventry City",
}

MATCH_COLUMNS = ["date", "season", "home_team", "away_team", "home_goals", "away_goals", "result"]


def canonical_team(name: str) -> str:
    stripped_name = str(name).strip()
    return CANONICAL_ALIASES.get(stripped_name, stripped_name)


def _name_mapper(known_teams: set[str] | None = None):
    """Return a function mapping a source's club name to the canonical one.

    Explicit aliases win; otherwise a case-insensitive match against `known_teams` (names already
    in the matches table); otherwise the name is kept as it is.
    """
    alias_by_lowercase_name = {
        name.lower(): canonical for name, canonical in CANONICAL_ALIASES.items()
    }
    known_team_by_lowercase_name = {team.lower(): team for team in (known_teams or set())}

    def to_canonical(name: str) -> str:
        stripped_name = str(name).strip()
        lowercase_name = stripped_name.lower()
        return (
            alias_by_lowercase_name.get(lowercase_name)
            or known_team_by_lowercase_name.get(lowercase_name)
            or stripped_name
        )

    return to_canonical


def _require_columns(frame: pd.DataFrame, required: set[str], description: str) -> None:
    missing_columns = required - set(frame.columns)
    if missing_columns:
        raise ValueError(f"{description} frame missing columns: {sorted(missing_columns)}")


def _unmapped_teams(matches: pd.DataFrame, known_teams: set[str] | None) -> list[str]:
    """Clubs in `matches` that are not in `known_teams`, so a join gap is visible, not silent."""
    if not known_teams or matches.empty:
        return []
    clubs_used = set(matches["home_team"]) | set(matches["away_team"])
    return sorted(clubs_used - set(known_teams))


def parse_footballdata_dates(dates: pd.Series) -> pd.Series:
    """football-data.co.uk mixes dd/mm/yyyy (newer files) and dd/mm/yy (older ones).

    Parsing each format explicitly avoids pandas guessing, which can silently swap day and month.
    """
    text = dates.astype(str).str.strip()
    parsed = pd.to_datetime(text, format="%d/%m/%Y", errors="coerce")
    failed_four_digit_year = parsed.isna()
    if failed_four_digit_year.any():
        parsed.loc[failed_four_digit_year] = pd.to_datetime(
            text[failed_four_digit_year], format="%d/%m/%y", errors="coerce"
        )
    return parsed


def clean_footballdata(raw: pd.DataFrame, season: int) -> pd.DataFrame:
    """Raw football-data.co.uk frame -> canonical match table.

    Unplayed fixtures (no full-time score) are dropped; they are not results.
    """
    _require_columns(raw, {"Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"}, "football-data")

    rows = raw.dropna(subset=["Date", "HomeTeam", "AwayTeam"]).copy()
    rows["date"] = parse_footballdata_dates(rows["Date"])
    played_rows = rows.dropna(subset=["date", "FTHG", "FTAG", "FTR"])

    matches = pd.DataFrame(
        {
            "date": played_rows["date"].dt.date,
            "season": season,
            "home_team": played_rows["HomeTeam"].map(canonical_team),
            "away_team": played_rows["AwayTeam"].map(canonical_team),
            "home_goals": played_rows["FTHG"].astype(int),
            "away_goals": played_rows["FTAG"].astype(int),
            "result": played_rows["FTR"].astype(str),
        }
    )
    return matches[MATCH_COLUMNS].sort_values(["date", "home_team"]).reset_index(drop=True)


PREMIER_LEAGUE_NAME = "Barclays Premier League"
# Used to find the Premier League by its teams when the file only has numeric league ids.
PL_SENTINEL_CLUBS = {
    "arsenal",
    "chelsea",
    "liverpool",
    "manchester city",
    "manchester united",
    "tottenham hotspur",
}
MIN_SENTINEL_CLUBS = 4
MAX_TEAMS_IN_A_LEAGUE_SEASON = 24
SPI_COLUMNS_TO_KEEP = [
    "date",
    "season",
    "home_team",
    "away_team",
    "spi1",
    "spi2",
    "prob1",
    "prob2",
    "probtie",
    "proj_score1",
    "proj_score2",
    "score1",
    "score2",
    "xg1",
    "xg2",
    "nsxg1",
    "nsxg2",
]


def _find_premier_league_id(df: pd.DataFrame) -> int:
    """Pick the league_id that looks like the Premier League.

    A league qualifies if it includes at least 4 of the 6 sentinel clubs AND never has more
    than 24 distinct teams in one season. The size rule matters: European competitions such as
    the Champions League also contain several English clubs, but they have 32+ teams a season.
    """
    home_and_away_sides = [
        df[["league_id", "season", column]].rename(columns={column: "team"})
        for column in ("team1", "team2")
    ]
    appearances = pd.concat(home_and_away_sides)
    appearances["team"] = appearances["team"].astype(str).str.strip().str.lower()

    teams_per_season = appearances.groupby(["league_id", "season"])["team"].nunique()
    biggest_season_per_league = teams_per_season.groupby("league_id").max()
    sentinel_appearances = appearances[appearances["team"].isin(PL_SENTINEL_CLUBS)]
    sentinel_clubs_per_league = sentinel_appearances.groupby("league_id")["team"].nunique()

    has_enough_sentinels = sentinel_clubs_per_league >= MIN_SENTINEL_CLUBS
    biggest_season = biggest_season_per_league.reindex(sentinel_clubs_per_league.index)
    is_small_enough = biggest_season <= MAX_TEAMS_IN_A_LEAGUE_SEASON
    candidates = sentinel_clubs_per_league[has_enough_sentinels & is_small_enough]
    if candidates.empty:
        league_ids_present = sorted(df["league_id"].unique().tolist())[:20]
        raise ValueError(
            "no Premier League found in the SPI file: no league with about 20 teams per season "
            "that includes the big English clubs "
            f"(league_ids present: {league_ids_present})"
        )
    return candidates.idxmax()


def _add_spi_season(spi: pd.DataFrame) -> pd.DataFrame:
    """Season column as an int. If the file has none, derive it from the match date."""
    spi = spi.copy()
    if "season" not in spi.columns:
        year = spi["_ts"].dt.year
        starts_in_autumn = spi["_ts"].dt.month >= 8
        spi["season"] = year.where(starts_in_autumn, year - 1)
    spi["season"] = spi["season"].astype(int)
    return spi


def _only_premier_league(spi: pd.DataFrame) -> pd.DataFrame:
    if "league" in spi.columns:
        return spi[spi["league"] == PREMIER_LEAGUE_NAME]
    if "league_id" in spi.columns:
        return spi[spi["league_id"] == _find_premier_league_id(spi)]
    raise ValueError("SPI frame has neither a 'league' nor a 'league_id' column")


def clean_spi(raw: pd.DataFrame, known_teams: set[str] | None = None) -> pd.DataFrame:
    """Raw 538 SPI archive -> Premier League rows with canonical team names.

    Copes with both published layouts: files with `league` and `season` columns, and files
    with only a numeric `league_id` (the Premier League is then found from its clubs, and the
    season is derived from the date: August onward belongs to that calendar year's season).

    Team names are matched case-insensitively against `known_teams` (the names already in the
    matches table). Names that cannot be matched are listed in `result.attrs["unmapped_teams"]`
    so a join gap is visible instead of silently dropping rows.
    """
    _require_columns(raw, {"date", "team1", "team2", "prob1", "prob2", "probtie"}, "SPI")

    spi = raw.copy()
    spi["_ts"] = pd.to_datetime(spi["date"], errors="coerce")
    spi = spi.dropna(subset=["_ts"])
    spi = _add_spi_season(spi)
    spi = _only_premier_league(spi)
    spi["date"] = spi["_ts"].dt.date

    to_canonical = _name_mapper(known_teams)
    spi["home_team"] = spi["team1"].map(to_canonical)
    spi["away_team"] = spi["team2"].map(to_canonical)

    columns_present = [column for column in SPI_COLUMNS_TO_KEEP if column in spi.columns]
    cleaned = spi[columns_present].drop_duplicates(
        subset=["season", "home_team", "away_team"], keep="last"
    )
    cleaned = cleaned.reset_index(drop=True)
    cleaned.attrs["unmapped_teams"] = _unmapped_teams(cleaned, known_teams)
    return cleaned


FPL_TIMEZONE = "Europe/London"


def _team_names_by_fpl_id(teams_raw: list[dict], known_teams: set[str] | None) -> dict[int, str]:
    to_canonical = _name_mapper(known_teams)
    return {int(team["id"]): to_canonical(team["name"]) for team in teams_raw if "id" in team}


def _parse_kickoff(kickoff_raw: str | None) -> pd.Timestamp:
    """UTC kickoff time, or NaT if the feed has none (or it cannot be parsed)."""
    if not kickoff_raw:
        return pd.NaT
    return pd.to_datetime(kickoff_raw, utc=True, errors="coerce")


def _format_utc(kickoff: pd.Timestamp) -> str | None:
    if pd.isna(kickoff):
        return None
    return kickoff.strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_full_time(fixture: dict) -> bool:
    return bool(fixture.get("finished") or fixture.get("finished_provisional"))


def _result_letter(home_goals: int, away_goals: int) -> str:
    if home_goals > away_goals:
        return "H"
    if home_goals < away_goals:
        return "A"
    return "D"


FIXTURE_COLUMNS = ["season", "matchweek", "kickoff_utc", "date", "home_team", "away_team"]


def _upcoming_fixture_row(fixture: dict, team_names: dict[int, str], season: int) -> dict | None:
    """One schedule row for a fixture that has not finished, or None if it should be skipped."""
    if _is_full_time(fixture):
        return None
    home_id, away_id = fixture.get("team_h"), fixture.get("team_a")
    if home_id not in team_names or away_id not in team_names:
        return None

    kickoff = _parse_kickoff(fixture.get("kickoff_time"))
    gameweek = fixture.get("event")
    return {
        "season": season,
        "matchweek": int(gameweek) if gameweek is not None else pd.NA,
        "kickoff_utc": _format_utc(kickoff),
        "date": kickoff.date() if pd.notna(kickoff) else None,
        "home_team": team_names[home_id],
        "away_team": team_names[away_id],
    }


def clean_fpl_fixtures(
    fixtures_raw: list[dict],
    teams_raw: list[dict],
    season: int,
    known_teams: set[str] | None = None,
) -> pd.DataFrame:
    """Raw FPL fixtures + teams JSON -> canonical upcoming fixture schedule."""
    team_names = _team_names_by_fpl_id(teams_raw, known_teams)
    rows = [_upcoming_fixture_row(fixture, team_names, season) for fixture in fixtures_raw]
    schedule = pd.DataFrame([row for row in rows if row is not None], columns=FIXTURE_COLUMNS)

    if not schedule.empty:
        schedule["matchweek"] = schedule["matchweek"].astype("Int64")
        schedule = schedule.sort_values(
            ["date", "kickoff_utc", "home_team"], na_position="last"
        ).reset_index(drop=True)
    schedule.attrs["unmapped_teams"] = _unmapped_teams(schedule, known_teams)
    return schedule


def _finished_match_row(
    fixture: dict,
    team_names: dict[int, str],
    season: int,
    season_window: tuple[dt.date, dt.date],
) -> dict | None:
    """One result row for a finished fixture, or None if it is unusable or outside the season."""
    if not _is_full_time(fixture):
        return None
    home_goals, away_goals = fixture.get("team_h_score"), fixture.get("team_a_score")
    if home_goals is None or away_goals is None:
        return None
    home_id, away_id = fixture.get("team_h"), fixture.get("team_a")
    if home_id not in team_names or away_id not in team_names:
        return None

    kickoff = _parse_kickoff(fixture.get("kickoff_time"))
    if pd.isna(kickoff):
        return None
    match_day = kickoff.tz_convert(FPL_TIMEZONE).date()
    window_start, window_end = season_window
    if not window_start <= match_day <= window_end:
        return None

    home_goals, away_goals = int(home_goals), int(away_goals)
    return {
        "date": match_day,
        "season": season,
        "home_team": team_names[home_id],
        "away_team": team_names[away_id],
        "home_goals": home_goals,
        "away_goals": away_goals,
        "result": _result_letter(home_goals, away_goals),
    }


def clean_fpl_results(
    fixtures_raw: list[dict],
    teams_raw: list[dict],
    season: int,
    known_teams: set[str] | None = None,
) -> pd.DataFrame:
    """Raw FPL fixtures + teams JSON -> finished matches in the canonical match schema.

    This is the fast lane for results: the FPL feed reports a score soon after full time, long
    before football-data.co.uk updates. A fixture counts once FPL sets `finished_provisional`
    (full time) or `finished`; `finished` alone is too slow, because FPL only sets it after
    checking bonus points, which can be a day later. Both scores must be present. The match date
    is the kickoff converted to UK time, which is how football-data dates its rows. Fixtures
    outside the season's August-to-July window are dropped, so a feed that has not yet rolled
    over to the new season cannot tag old results with the wrong season.
    """
    team_names = _team_names_by_fpl_id(teams_raw, known_teams)
    season_window = (dt.date(season, 8, 1), dt.date(season + 1, 7, 31))
    rows = [
        _finished_match_row(fixture, team_names, season, season_window) for fixture in fixtures_raw
    ]

    results = pd.DataFrame([row for row in rows if row is not None], columns=MATCH_COLUMNS)
    results = results.astype({"season": "int64", "home_goals": "int64", "away_goals": "int64"})
    results = results.sort_values(["date", "home_team"]).reset_index(drop=True)
    results.attrs["unmapped_teams"] = _unmapped_teams(results, known_teams)
    return results
