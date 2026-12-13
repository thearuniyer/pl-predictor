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
    name = str(name).strip()
    return CANONICAL_ALIASES.get(name, name)


def _name_mapper(known_teams: set[str] | None = None):
    """Return a function mapping a source's club name to the canonical one.

    Explicit aliases win; otherwise a case-insensitive match against `known_teams` (names already
    in the matches table); otherwise the name is kept as it is.
    """
    alias_ci = {k.lower(): v for k, v in CANONICAL_ALIASES.items()}
    known_ci = {t.lower(): t for t in (known_teams or set())}

    def to_canonical(name: str) -> str:
        key = str(name).strip().lower()
        return alias_ci.get(key) or known_ci.get(key) or str(name).strip()

    return to_canonical


def parse_footballdata_dates(dates: pd.Series) -> pd.Series:
    """football-data.co.uk mixes dd/mm/yyyy (newer files) and dd/mm/yy (older ones).

    Parsing each format explicitly avoids pandas guessing, which can silently swap day and month.
    """
    text = dates.astype(str).str.strip()
    parsed = pd.to_datetime(text, format="%d/%m/%Y", errors="coerce")
    missing = parsed.isna()
    if missing.any():
        parsed.loc[missing] = pd.to_datetime(text[missing], format="%d/%m/%y", errors="coerce")
    return parsed


def clean_footballdata(raw: pd.DataFrame, season: int) -> pd.DataFrame:
    """Raw football-data.co.uk frame -> canonical match table.

    Unplayed fixtures (no full-time score) are dropped; they are not results.
    """
    required = {"Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"}
    missing = required - set(raw.columns)
    if missing:
        raise ValueError(f"football-data frame missing columns: {sorted(missing)}")

    df = raw.dropna(subset=["Date", "HomeTeam", "AwayTeam"]).copy()
    df["date"] = parse_footballdata_dates(df["Date"])
    df = df.dropna(subset=["date", "FTHG", "FTAG", "FTR"])

    out = pd.DataFrame(
        {
            "date": df["date"].dt.date,
            "season": season,
            "home_team": df["HomeTeam"].map(canonical_team),
            "away_team": df["AwayTeam"].map(canonical_team),
            "home_goals": df["FTHG"].astype(int),
            "away_goals": df["FTAG"].astype(int),
            "result": df["FTR"].astype(str),
        }
    )
    return out[MATCH_COLUMNS].sort_values(["date", "home_team"]).reset_index(drop=True)


PREMIER_LEAGUE_NAME = "Barclays Premier League"
# Used to find the Premier League by its teams when the file only has numeric league ids.
PL_SENTINEL_CLUBS = {
    "arsenal", "chelsea", "liverpool", "manchester city", "manchester united", "tottenham hotspur",
}


def _find_premier_league_id(df: pd.DataFrame) -> int:
    """Pick the league_id that looks like the Premier League.

    A league qualifies if it includes at least 4 of the 6 sentinel clubs AND never has more
    than 24 distinct teams in one season. The size rule matters: European competitions such as
    the Champions League also contain several English clubs, but they have 32+ teams a season.
    """
    sides = [
        df[["league_id", "season", col]].rename(columns={col: "team"})
        for col in ("team1", "team2")
    ]
    teams = pd.concat(sides)
    teams["team"] = teams["team"].astype(str).str.strip().str.lower()
    max_teams = teams.groupby(["league_id", "season"])["team"].nunique().groupby("league_id").max()
    sentinel = teams[teams["team"].isin(PL_SENTINEL_CLUBS)].groupby("league_id")["team"].nunique()
    candidates = sentinel[(sentinel >= 4) & (max_teams.reindex(sentinel.index) <= 24)]
    if candidates.empty:
        raise ValueError(
            "no Premier League found in the SPI file: no league with about 20 teams per season "
            "that includes the big English clubs "
            f"(league_ids present: {sorted(df['league_id'].unique().tolist())[:20]})"
        )
    return candidates.idxmax()


def clean_spi(raw: pd.DataFrame, known_teams: set[str] | None = None) -> pd.DataFrame:
    """Raw 538 SPI archive -> Premier League rows with canonical team names.

    Copes with both published layouts: files with `league` and `season` columns, and files
    with only a numeric `league_id` (the Premier League is then found from its clubs, and the
    season is derived from the date: August onward belongs to that calendar year's season).

    Team names are matched case-insensitively against `known_teams` (the names already in the
    matches table). Names that cannot be matched are listed in `result.attrs["unmapped_teams"]`
    so a join gap is visible instead of silently dropping rows.
    """
    required = {"date", "team1", "team2", "prob1", "prob2", "probtie"}
    missing = required - set(raw.columns)
    if missing:
        raise ValueError(f"SPI frame missing columns: {sorted(missing)}")

    df = raw.copy()
    df["_ts"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["_ts"])
    if "season" not in df.columns:
        df["season"] = df["_ts"].dt.year.where(df["_ts"].dt.month >= 8, df["_ts"].dt.year - 1)
    df["season"] = df["season"].astype(int)

    if "league" in df.columns:
        df = df[df["league"] == PREMIER_LEAGUE_NAME]
    elif "league_id" in df.columns:
        df = df[df["league_id"] == _find_premier_league_id(df)]
    else:
        raise ValueError("SPI frame has neither a 'league' nor a 'league_id' column")
    df["date"] = df["_ts"].dt.date

    to_canonical = _name_mapper(known_teams)

    df["home_team"] = df["team1"].map(to_canonical)
    df["away_team"] = df["team2"].map(to_canonical)

    keep = [
        "date", "season", "home_team", "away_team", "spi1", "spi2",
        "prob1", "prob2", "probtie", "proj_score1", "proj_score2", "score1", "score2",
        "xg1", "xg2", "nsxg1", "nsxg2",
    ]
    out = df[[c for c in keep if c in df.columns]].drop_duplicates(
        subset=["season", "home_team", "away_team"], keep="last"
    )
    out = out.reset_index(drop=True)
    if known_teams:
        used = set(out["home_team"]) | set(out["away_team"])
        out.attrs["unmapped_teams"] = sorted(used - set(known_teams))
    else:
        out.attrs["unmapped_teams"] = []
    return out


def clean_fpl_fixtures(
    fixtures_raw: list[dict],
    teams_raw: list[dict],
    season: int,
    known_teams: set[str] | None = None,
) -> pd.DataFrame:
    """Raw FPL fixtures + teams JSON -> canonical upcoming fixture schedule."""
    to_canonical = _name_mapper(known_teams)

    id_to_team = {int(t["id"]): to_canonical(t["name"]) for t in teams_raw if "id" in t}

    rows = []
    for item in fixtures_raw:
        if item.get("finished") or item.get("finished_provisional"):
            continue
        home_id, away_id = item.get("team_h"), item.get("team_a")
        if home_id not in id_to_team or away_id not in id_to_team:
            continue
        kickoff_raw = item.get("kickoff_time")
        kickoff_ts = pd.to_datetime(kickoff_raw, utc=True, errors="coerce") if kickoff_raw else pd.NaT
        event = item.get("event")
        rows.append(
            {
                "season": season,
                "matchweek": int(event) if event is not None else pd.NA,
                "kickoff_utc": kickoff_ts.strftime("%Y-%m-%dT%H:%M:%SZ")
                if pd.notna(kickoff_ts)
                else None,
                "date": kickoff_ts.date() if pd.notna(kickoff_ts) else None,
                "home_team": id_to_team[home_id],
                "away_team": id_to_team[away_id],
            }
        )

    columns = ["season", "matchweek", "kickoff_utc", "date", "home_team", "away_team"]
    out = pd.DataFrame(rows, columns=columns)
    if not out.empty:
        out["matchweek"] = out["matchweek"].astype("Int64")
        out = out.sort_values(
            ["date", "kickoff_utc", "home_team"], na_position="last"
        ).reset_index(drop=True)
    if known_teams and not out.empty:
        used = set(out["home_team"]) | set(out["away_team"])
        out.attrs["unmapped_teams"] = sorted(used - set(known_teams))
    else:
        out.attrs["unmapped_teams"] = []
    return out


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
    checking bonus points, which can be a day later. Both scores must be present. The match date is the kickoff converted to UK time, which is how football-data dates
    its rows. Fixtures outside the season's August-to-July window are dropped, so a feed that
    has not yet rolled over to the new season cannot tag old results with the wrong season.
    """
    to_canonical = _name_mapper(known_teams)
    id_to_team = {int(t["id"]): to_canonical(t["name"]) for t in teams_raw if "id" in t}
    window_start, window_end = dt.date(season, 8, 1), dt.date(season + 1, 7, 31)

    rows = []
    for item in fixtures_raw:
        if not (item.get("finished") or item.get("finished_provisional")):
            continue
        home_goals, away_goals = item.get("team_h_score"), item.get("team_a_score")
        home_id, away_id = item.get("team_h"), item.get("team_a")
        if home_goals is None or away_goals is None:
            continue
        if home_id not in id_to_team or away_id not in id_to_team:
            continue
        kickoff_raw = item.get("kickoff_time")
        kickoff = pd.to_datetime(kickoff_raw, utc=True, errors="coerce") if kickoff_raw else pd.NaT
        if pd.isna(kickoff):
            continue
        day = kickoff.tz_convert("Europe/London").date()
        if not window_start <= day <= window_end:
            continue
        home_goals, away_goals = int(home_goals), int(away_goals)
        rows.append(
            {
                "date": day,
                "season": season,
                "home_team": id_to_team[home_id],
                "away_team": id_to_team[away_id],
                "home_goals": home_goals,
                "away_goals": away_goals,
                "result": "H" if home_goals > away_goals else "A" if home_goals < away_goals else "D",
            }
        )

    out = pd.DataFrame(rows, columns=MATCH_COLUMNS).astype(
        {"season": "int64", "home_goals": "int64", "away_goals": "int64"}
    )
    out = out.sort_values(["date", "home_team"]).reset_index(drop=True)
    if known_teams and not out.empty:
        used = set(out["home_team"]) | set(out["away_team"])
        out.attrs["unmapped_teams"] = sorted(used - set(known_teams))
    else:
        out.attrs["unmapped_teams"] = []
    return out
