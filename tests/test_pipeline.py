"""Cleaning, storage, quality checks and the `run` command."""

from types import SimpleNamespace

import pandas as pd
import pytest

from plpredict import checks, clean, cli, storage

FOOTBALL_DATA_COLUMNS = ["Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"]


def football_data_frame(rows):
    return pd.DataFrame(rows, columns=FOOTBALL_DATA_COLUMNS)


def single_match_frame(home_goals, away_goals, result, home="Arsenal", away="Fulham"):
    raw = football_data_frame([["10/08/2024", home, away, home_goals, away_goals, result]])
    return clean.clean_footballdata(raw, 2024)


# --- cleaning football-data.co.uk ---------------------------------------------------------


def test_canonical_team_maps_aliases():
    assert clean.canonical_team("Man United") == "Manchester United"
    assert clean.canonical_team("  Spurs ") == "Tottenham Hotspur"
    assert clean.canonical_team("Arsenal") == "Arsenal"
    assert clean.canonical_team("Coventry") == "Coventry City"


def test_clean_footballdata_drops_unplayed_and_normalises():
    raw = football_data_frame(
        [
            ["10/08/2024", "Man United", "Fulham", 1, 0, "H"],
            ["17/08/2024", "Arsenal", "Wolves", 2, 0, "H"],
            ["24/08/2024", "Spurs", "Everton", None, None, None],  # not played yet
        ]
    )
    cleaned = clean.clean_footballdata(raw, 2024)
    assert len(cleaned) == 2
    assert set(cleaned["home_team"]) == {"Manchester United", "Arsenal"}
    assert "Wolverhampton Wanderers" in set(cleaned["away_team"])
    assert cleaned["home_goals"].dtype.kind == "i"


def test_dates_parse_both_formats_without_swapping_day_and_month():
    dates = pd.Series(["05/03/2017", "05/03/17", "13/01/2018", " 02/11/18 "])
    parsed = clean.parse_footballdata_dates(dates)
    assert list(parsed.dt.strftime("%Y-%m-%d")) == [
        "2017-03-05",
        "2017-03-05",
        "2018-01-13",
        "2018-11-02",
    ]


def test_clean_footballdata_rejects_missing_columns():
    with pytest.raises(ValueError):
        clean.clean_footballdata(pd.DataFrame({"Date": ["10/08/2024"]}), 2024)


# --- storage ------------------------------------------------------------------------------


def test_upsert_is_idempotent():
    connection = storage.connect(":memory:")
    matches = single_match_frame(1, 0, "H", home="Man United")
    storage.upsert_matches(connection, matches)
    storage.upsert_matches(connection, matches)
    assert connection.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 1


def test_upsert_updates_corrected_score():
    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, single_match_frame(1, 0, "H"))
    storage.upsert_matches(connection, single_match_frame(2, 0, "H"))
    assert connection.execute("SELECT home_goals FROM matches").fetchone()[0] == 2


# --- simple quality checks ----------------------------------------------------------------


def test_checks_catch_inconsistent_result():
    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, single_match_frame(3, 0, "A"))  # 3-0 cannot be an away win
    assert not checks.check_result_matches_score(connection).ok


def test_checks_pass_on_clean_data():
    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, single_match_frame(3, 0, "H"))
    assert checks.check_result_matches_score(connection).ok
    assert checks.check_impossible_values(connection).ok
    assert checks.check_duplicate_fixtures(connection).ok


# --- season completeness ------------------------------------------------------------------

CLUBS = [f"Club {i:02d}" for i in range(20)]


def season_frame(season, pairings, start="2024-08-17"):
    """Matches for `season` from (home, away) pairs, ten per week, all home wins."""
    first_matchday = pd.Timestamp(start)
    rows = [
        {
            "date": (first_matchday + pd.Timedelta(days=7 * (index // 10))).date(),
            "season": season,
            "home_team": home,
            "away_team": away,
            "home_goals": 1,
            "away_goals": 0,
            "result": "H",
        }
        for index, (home, away) in enumerate(pairings)
    ]
    return pd.DataFrame(rows)


def database_with(*frames):
    connection = storage.connect(":memory:")
    for frame in frames:
        storage.upsert_matches(connection, frame)
    return connection


def opening_matchweek():
    """Ten matches, every club plays once: 20 clubs overall but only 10 have hosted."""
    return [(CLUBS[2 * i], CLUBS[2 * i + 1]) for i in range(10)]


def all_pairings(clubs):
    return [(home, away) for home in clubs for away in clubs if home != away]


def test_season_completeness_passes_in_the_opening_matchweek():
    # Regression: counting only home teams saw 10 clubs here and failed the whole refresh.
    connection = database_with(season_frame(2026, opening_matchweek()))
    assert checks.check_season_completeness(connection).ok


def test_season_completeness_allows_a_short_latest_season():
    only_ten_clubs_have_played = opening_matchweek()[:5]
    connection = database_with(season_frame(2026, only_ten_clubs_have_played))
    assert checks.check_season_completeness(connection).ok


def test_season_completeness_flags_missing_clubs_once_the_season_is_underway():
    thirty_matches_between_19_clubs = all_pairings(CLUBS[:19])[: checks.EARLY_SEASON_MATCHES]
    result = checks.check_season_completeness(
        database_with(season_frame(2026, thirty_matches_between_19_clubs))
    )
    assert not result.ok
    assert "19 clubs" in result.problems[0]


def test_season_completeness_flags_an_incomplete_earlier_season():
    finished_but_partial = season_frame(2025, opening_matchweek()[:5])
    # The latest season gets its own dates so its rows do not collide with the earlier season's.
    latest = season_frame(2026, opening_matchweek(), start="2026-08-15")
    result = checks.check_season_completeness(database_with(finished_but_partial, latest))
    assert not result.ok
    assert result.problems[0].startswith("season 2025")


def test_season_completeness_flags_too_many_clubs_even_early_in_a_season():
    eleven_matches_between_22_clubs = [
        (f"Club {2 * i:02d}", f"Club {2 * i + 1:02d}") for i in range(11)
    ]
    result = checks.check_season_completeness(
        database_with(season_frame(2026, eleven_matches_between_22_clubs))
    )
    assert not result.ok
    assert "alias" in result.problems[0]


def test_season_completeness_passes_a_full_season():
    full_season = season_frame(2024, all_pairings(CLUBS))
    assert len(full_season) == 380
    assert checks.check_season_completeness(database_with(full_season)).ok


def test_season_completeness_flags_an_extra_match():
    full_season = season_frame(2024, all_pairings(CLUBS))
    extra_rematch = season_frame(2024, [(CLUBS[0], CLUBS[1])], start="2025-06-01")
    # One load is the whole season, so the extra match goes in the same frame.
    result = checks.check_season_completeness(
        database_with(pd.concat([full_season, extra_rematch]))
    )
    assert not result.ok
    assert "381 matches" in result.problems[0]


def test_season_completeness_passes_on_an_empty_database():
    assert checks.check_season_completeness(storage.connect(":memory:")).ok


# --- cleaning the archived 538 forecasts --------------------------------------------------

BIG_ENGLISH_CLUBS = [
    "arsenal",
    "chelsea",
    "liverpool",
    "manchester city",
    "manchester united",
    "tottenham hotspur",
]
KNOWN_CLUBS = {
    "Arsenal",
    "Chelsea",
    "Liverpool",
    "Manchester City",
    "Manchester United",
    "Tottenham Hotspur",
    "Wolverhampton Wanderers",
}


def spi_row(date, league_id, home, away):
    return {
        "date": date,
        "league_id": league_id,
        "team1": home,
        "team2": away,
        "prob1": 0.5,
        "prob2": 0.3,
        "probtie": 0.2,
    }


def round_robin_chain(date, league_id, teams):
    """One row per team, each playing the next one in the list (wrapping round)."""
    return [
        spi_row(date, league_id, teams[index], teams[(index + 1) % len(teams)])
        for index in range(len(teams))
    ]


def spi_league_id_frame():
    """Mimics the file that has `league_id` and lowercase names, with no league/season columns."""
    premier_league = [
        spi_row("2020-09-12", 2411, "arsenal", "chelsea"),
        spi_row("2021-01-16", 2411, "liverpool", "manchester city"),
        spi_row("2021-02-06", 2411, "manchester united", "tottenham hotspur"),
        spi_row("2021-02-13", 2411, "mystery fc", "wolverhampton"),
    ]
    ligue_1 = [
        spi_row("2020-09-12", 1843, "bastia", "as monaco"),
        spi_row("2020-09-13", 1843, "lyon", "nice"),
    ]
    return pd.DataFrame(premier_league + ligue_1)


def test_clean_spi_finds_premier_league_by_league_id_and_derives_season():
    cleaned = clean.clean_spi(spi_league_id_frame(), known_teams=KNOWN_CLUBS)
    assert len(cleaned) == 4  # French league rows dropped
    # Sep 2020 and Jan/Feb 2021 all belong to the 2020/21 season
    assert set(cleaned["season"]) == {2020}
    assert "Manchester City" in set(cleaned["away_team"])  # lowercase name mapped to canonical
    assert "Wolverhampton Wanderers" in set(cleaned["away_team"])  # alias applied
    assert cleaned.attrs["unmapped_teams"] == ["mystery fc"]


def test_clean_spi_season_boundary_is_august():
    raw = spi_league_id_frame().iloc[:3].copy()
    raw["date"] = ["2020-07-26", "2020-08-01", "2021-05-23"]
    cleaned = clean.clean_spi(raw, known_teams=KNOWN_CLUBS).sort_values("date")
    assert list(cleaned["season"]) == [2019, 2020, 2020]


def champions_league_style_rows():
    """All six big English clubs, but 36 teams in one season, so not a 20-team league."""
    teams = BIG_ENGLISH_CLUBS + [f"club {i}" for i in range(30)]
    return round_robin_chain("2017-09-12", 1818, teams)


def test_clean_spi_does_not_mistake_champions_league_for_premier_league():
    with pytest.raises(ValueError, match="no Premier League"):
        clean.clean_spi(pd.DataFrame(champions_league_style_rows()))


def test_clean_spi_picks_the_domestic_league_when_both_are_present():
    english_teams = BIG_ENGLISH_CLUBS + [f"english club {i}" for i in range(14)]
    premier_league_rows = round_robin_chain("2017-09-16", 2411, english_teams)

    cleaned = clean.clean_spi(pd.DataFrame(champions_league_style_rows() + premier_league_rows))
    assert len(cleaned) == len(english_teams)
    assert not any(team.startswith("club ") for team in set(cleaned["home_team"]))


def test_clean_spi_raises_when_no_premier_league_present():
    only_french_league = spi_league_id_frame()
    only_french_league = only_french_league[only_french_league["league_id"] == 1843]
    with pytest.raises(ValueError, match="no Premier League"):
        clean.clean_spi(only_french_league)


def test_clean_spi_filters_to_premier_league():
    raw = pd.DataFrame(
        {
            "season": [2020, 2020],
            "date": ["2020-09-12", "2020-09-12"],
            "league": ["Barclays Premier League", "Spanish Primera Division"],
            "team1": ["Man City", "Barcelona"],
            "team2": ["Leeds", "Sevilla"],
            "prob1": [0.7, 0.6],
            "prob2": [0.1, 0.2],
            "probtie": [0.2, 0.2],
        }
    )
    cleaned = clean.clean_spi(raw)
    assert len(cleaned) == 1
    assert cleaned.loc[0, "home_team"] == "Manchester City"
    assert cleaned.loc[0, "away_team"] == "Leeds United"


# --- command line -------------------------------------------------------------------------


def test_parse_seasons_accepts_ranges_lists_and_empty():
    assert cli.parse_seasons("2018-2020") == [2018, 2019, 2020]
    assert cli.parse_seasons("2018,2021") == [2018, 2021]
    assert cli.parse_seasons("") == []


def scheduled_fpl_fixture(gameweek, finished, kickoff, home_id, away_id):
    return {
        "event": gameweek,
        "finished": finished,
        "kickoff_time": kickoff,
        "team_h": home_id,
        "team_a": away_id,
    }


def test_clean_fpl_fixtures_maps_teams_and_drops_finished():
    teams = [
        {"id": 1, "name": "Arsenal"},
        {"id": 2, "name": "Man Utd"},
        {"id": 3, "name": "Spurs"},
    ]

    raw_fixtures = [
        scheduled_fpl_fixture(12, True, "2026-11-20T15:00:00Z", home_id=1, away_id=2),
        scheduled_fpl_fixture(14, False, "2026-12-06T17:30:00Z", home_id=2, away_id=3),
        scheduled_fpl_fixture(None, False, None, home_id=3, away_id=1),
    ]
    schedule = clean.clean_fpl_fixtures(
        raw_fixtures,
        teams,
        season=2026,
        known_teams={"Arsenal", "Manchester United", "Tottenham Hotspur"},
    )

    assert len(schedule) == 2  # the finished fixture is not upcoming
    assert schedule.loc[0, "home_team"] == "Manchester United"
    assert schedule.loc[0, "away_team"] == "Tottenham Hotspur"
    assert int(schedule.loc[0, "matchweek"]) == 14
    assert str(schedule.loc[0, "date"]) == "2026-12-06"
    assert pd.isna(schedule.loc[1, "date"])  # no kickoff time announced yet
    assert schedule.attrs["unmapped_teams"] == []


def test_cmd_run_executes_all_steps_and_stops_on_failure(monkeypatch):
    steps_run = []

    def fake_subprocess_run(command, check=False):
        steps_run.append(command[0])
        return SimpleNamespace(returncode=0)

    def fake_command(name, exit_code):
        def run_step(args):
            steps_run.append(name)
            return exit_code

        return run_step

    monkeypatch.setattr(cli.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(cli, "cmd_refresh", fake_command("refresh", 0))
    monkeypatch.setattr(cli, "cmd_simulate", fake_command("simulate", 0))
    monkeypatch.setattr(cli, "cmd_dashboard", fake_command("dashboard", 0))

    assert cli.main(["run"]) == 0
    steps_after_pytest_and_ruff = steps_run[2:]
    assert steps_after_pytest_and_ruff == ["refresh", "simulate", "dashboard"]

    steps_run.clear()
    monkeypatch.setattr(cli, "cmd_refresh", fake_command("refresh", 1))
    assert cli.main(["run", "--skip-checks"]) == 1
    assert steps_run == ["refresh"]  # nothing runs after the failed step
