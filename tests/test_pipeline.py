import pandas as pd
import pytest

from plpredict import checks, clean, storage


def raw_fd(rows):
    return pd.DataFrame(rows, columns=["Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"])


def test_canonical_team_maps_aliases():
    assert clean.canonical_team("Man United") == "Manchester United"
    assert clean.canonical_team("  Spurs ") == "Tottenham Hotspur"
    assert clean.canonical_team("Arsenal") == "Arsenal"
    assert clean.canonical_team("Coventry") == "Coventry City"


def test_clean_footballdata_drops_unplayed_and_normalises():
    raw = raw_fd(
        [
            ["10/08/2024", "Man United", "Fulham", 1, 0, "H"],
            ["17/08/2024", "Arsenal", "Wolves", 2, 0, "H"],
            ["24/08/2024", "Spurs", "Everton", None, None, None],  # unplayed
        ]
    )
    out = clean.clean_footballdata(raw, 2024)
    assert len(out) == 2
    assert set(out["home_team"]) == {"Manchester United", "Arsenal"}
    assert "Wolverhampton Wanderers" in set(out["away_team"])
    assert out["home_goals"].dtype.kind == "i"


def test_dates_parse_both_formats_without_swapping_day_and_month():
    dates = pd.Series(["05/03/2017", "05/03/17", "13/01/2018", " 02/11/18 "])
    out = clean.parse_footballdata_dates(dates)
    assert list(out.dt.strftime("%Y-%m-%d")) == [
        "2017-03-05", "2017-03-05", "2018-01-13", "2018-11-02",
    ]


def test_clean_footballdata_rejects_missing_columns():
    with pytest.raises(ValueError):
        clean.clean_footballdata(pd.DataFrame({"Date": ["10/08/2024"]}), 2024)


def test_upsert_is_idempotent():
    con = storage.connect(":memory:")
    df = clean.clean_footballdata(
        raw_fd([["10/08/2024", "Man United", "Fulham", 1, 0, "H"]]), 2024
    )
    storage.upsert_matches(con, df)
    storage.upsert_matches(con, df)
    assert con.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 1


def test_upsert_updates_corrected_score():
    con = storage.connect(":memory:")
    first = clean.clean_footballdata(raw_fd([["10/08/2024", "Arsenal", "Fulham", 1, 0, "H"]]), 2024)
    fixed = clean.clean_footballdata(raw_fd([["10/08/2024", "Arsenal", "Fulham", 2, 0, "H"]]), 2024)
    storage.upsert_matches(con, first)
    storage.upsert_matches(con, fixed)
    assert con.execute("SELECT home_goals FROM matches").fetchone()[0] == 2


def test_checks_catch_inconsistent_result():
    con = storage.connect(":memory:")
    bad = clean.clean_footballdata(raw_fd([["10/08/2024", "Arsenal", "Fulham", 3, 0, "A"]]), 2024)
    storage.upsert_matches(con, bad)
    assert not checks.check_result_matches_score(con).ok


def test_checks_pass_on_clean_data():
    con = storage.connect(":memory:")
    good = clean.clean_footballdata(raw_fd([["10/08/2024", "Arsenal", "Fulham", 3, 0, "H"]]), 2024)
    storage.upsert_matches(con, good)
    assert checks.check_result_matches_score(con).ok
    assert checks.check_impossible_values(con).ok
    assert checks.check_duplicate_fixtures(con).ok


CLUBS = [f"Club {i:02d}" for i in range(20)]


def season_frame(season, pairs, start="2024-08-17"):
    """Matches for `season` from (home, away) pairs, ten per week, all home wins."""
    first = pd.Timestamp(start)
    rows = [
        {
            "date": (first + pd.Timedelta(days=7 * (i // 10))).date(),
            "season": season,
            "home_team": home,
            "away_team": away,
            "home_goals": 1,
            "away_goals": 0,
            "result": "H",
        }
        for i, (home, away) in enumerate(pairs)
    ]
    return pd.DataFrame(rows)


def load(*frames):
    con = storage.connect(":memory:")
    for frame in frames:
        storage.upsert_matches(con, frame)
    return con


def opening_matchweek():
    """Ten matches, every club plays once: 20 clubs overall but only 10 have hosted."""
    return [(CLUBS[2 * i], CLUBS[2 * i + 1]) for i in range(10)]


def all_pairings(clubs):
    return [(h, a) for h in clubs for a in clubs if h != a]


def test_season_completeness_passes_in_the_opening_matchweek():
    # Regression: counting only home teams saw 10 clubs here and failed the whole refresh.
    con = load(season_frame(2026, opening_matchweek()))
    assert checks.check_season_completeness(con).ok


def test_season_completeness_allows_a_short_latest_season():
    con = load(season_frame(2026, opening_matchweek()[:5]))  # only 10 clubs have played so far
    assert checks.check_season_completeness(con).ok


def test_season_completeness_flags_missing_clubs_once_the_season_is_underway():
    pairs = all_pairings(CLUBS[:19])[: checks.EARLY_SEASON_MATCHES]  # 30 matches, 19 clubs
    result = checks.check_season_completeness(load(season_frame(2026, pairs)))
    assert not result.ok
    assert "19 clubs" in result.problems[0]


def test_season_completeness_flags_an_incomplete_earlier_season():
    earlier = season_frame(2025, opening_matchweek()[:5])  # a finished season cannot be partial
    latest = season_frame(2026, opening_matchweek(), start="2026-08-15")  # own dates: avoid PK clash
    result = checks.check_season_completeness(load(earlier, latest))
    assert not result.ok
    assert result.problems[0].startswith("season 2025")


def test_season_completeness_flags_too_many_clubs_even_early_in_a_season():
    pairs = [(f"Club {2 * i:02d}", f"Club {2 * i + 1:02d}") for i in range(11)]  # 22 clubs
    result = checks.check_season_completeness(load(season_frame(2026, pairs)))
    assert not result.ok
    assert "alias" in result.problems[0]


def test_season_completeness_passes_a_full_season_and_flags_an_extra_match():
    full = season_frame(2024, all_pairings(CLUBS))
    assert len(full) == 380
    assert checks.check_season_completeness(load(full)).ok

    rematch = season_frame(2024, [(CLUBS[0], CLUBS[1])], start="2025-06-01")
    # One load is the whole season, so the extra match goes in the same frame.
    result = checks.check_season_completeness(load(pd.concat([full, rematch])))
    assert not result.ok
    assert "381 matches" in result.problems[0]


def test_season_completeness_passes_on_an_empty_database():
    assert checks.check_season_completeness(storage.connect(":memory:")).ok


def spi_league_id_frame():
    """Mimics the file that has `league_id` and lowercase names, with no league/season columns."""
    pl = [
        ("2020-09-12", 2411, "arsenal", "chelsea"),
        ("2021-01-16", 2411, "liverpool", "manchester city"),
        ("2021-02-06", 2411, "manchester united", "tottenham hotspur"),
        ("2021-02-13", 2411, "mystery fc", "wolverhampton"),
    ]
    fr = [("2020-09-12", 1843, "bastia", "as monaco"), ("2020-09-13", 1843, "lyon", "nice")]
    rows = [
        {"date": d, "league_id": lid, "team1": a, "team2": b, "prob1": 0.5, "prob2": 0.3,
         "probtie": 0.2}
        for d, lid, a, b in pl + fr
    ]
    return pd.DataFrame(rows)


KNOWN = {
    "Arsenal", "Chelsea", "Liverpool", "Manchester City", "Manchester United",
    "Tottenham Hotspur", "Wolverhampton Wanderers",
}


def test_clean_spi_finds_premier_league_by_league_id_and_derives_season():
    out = clean.clean_spi(spi_league_id_frame(), known_teams=KNOWN)
    assert len(out) == 4  # French league rows dropped
    # Sep 2020 and Jan/Feb 2021 all belong to the 2020/21 season
    assert set(out["season"]) == {2020}
    assert "Manchester City" in set(out["away_team"])  # lowercase name mapped to canonical
    assert "Wolverhampton Wanderers" in set(out["away_team"])  # alias applied
    assert out.attrs["unmapped_teams"] == ["mystery fc"]  # unmatched names are reported


def test_clean_spi_season_boundary_is_august():
    raw = spi_league_id_frame().iloc[:3].copy()
    raw["date"] = ["2020-07-26", "2020-08-01", "2021-05-23"]
    out = clean.clean_spi(raw, known_teams=KNOWN).sort_values("date")
    assert list(out["season"]) == [2019, 2020, 2020]


def test_clean_spi_does_not_mistake_champions_league_for_premier_league():
    # A Champions League-style league: all six big English clubs, but 36 teams in one season.
    clubs = ["arsenal", "chelsea", "liverpool", "manchester city", "manchester united",
             "tottenham hotspur"]
    teams = clubs + [f"club {i}" for i in range(30)]
    rows = [
        {"date": "2017-09-12", "league_id": 1818, "team1": teams[i],
         "team2": teams[(i + 1) % len(teams)], "prob1": 0.4, "prob2": 0.3, "probtie": 0.3}
        for i in range(len(teams))
    ]
    with pytest.raises(ValueError, match="no Premier League"):
        clean.clean_spi(pd.DataFrame(rows))


def test_clean_spi_picks_the_domestic_league_when_both_are_present():
    clubs = ["arsenal", "chelsea", "liverpool", "manchester city", "manchester united",
             "tottenham hotspur"]
    cl_teams = clubs + [f"club {i}" for i in range(30)]
    cl = [
        {"date": "2017-09-12", "league_id": 1818, "team1": cl_teams[i],
         "team2": cl_teams[(i + 1) % len(cl_teams)], "prob1": 0.4, "prob2": 0.3, "probtie": 0.3}
        for i in range(len(cl_teams))
    ]
    pl_teams = clubs + [f"english club {i}" for i in range(14)]
    pl = [
        {"date": "2017-09-16", "league_id": 2411, "team1": pl_teams[i],
         "team2": pl_teams[(i + 1) % len(pl_teams)], "prob1": 0.4, "prob2": 0.3, "probtie": 0.3}
        for i in range(len(pl_teams))
    ]
    out = clean.clean_spi(pd.DataFrame(cl + pl))
    assert len(out) == len(pl_teams)
    assert not any(t.startswith("club ") for t in set(out["home_team"]))


def test_clean_spi_raises_when_no_premier_league_present():
    raw = spi_league_id_frame()
    raw = raw[raw["league_id"] == 1843]
    with pytest.raises(ValueError, match="no Premier League"):
        clean.clean_spi(raw)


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
    out = clean.clean_spi(raw)
    assert len(out) == 1
    assert out.loc[0, "home_team"] == "Manchester City"
    assert out.loc[0, "away_team"] == "Leeds United"


def test_parse_seasons_accepts_ranges_lists_and_empty():
    from plpredict.cli import parse_seasons

    assert parse_seasons("2018-2020") == [2018, 2019, 2020]
    assert parse_seasons("2018,2021") == [2018, 2021]
    assert parse_seasons("") == []


def test_clean_fpl_fixtures_maps_teams_and_drops_finished():
    teams = [
        {"id": 1, "name": "Arsenal"},
        {"id": 2, "name": "Man Utd"},
        {"id": 3, "name": "Spurs"},
    ]
    raw_fixtures = [
        {
            "event": 12,
            "finished": True,
            "kickoff_time": "2026-11-20T15:00:00Z",
            "team_h": 1,
            "team_a": 2,
        },
        {
            "event": 14,
            "finished": False,
            "kickoff_time": "2026-12-06T17:30:00Z",
            "team_h": 2,
            "team_a": 3,
        },
        {
            "event": None,
            "finished": False,
            "kickoff_time": None,
            "team_h": 3,
            "team_a": 1,
        },
    ]
    out = clean.clean_fpl_fixtures(
        raw_fixtures,
        teams,
        season=2026,
        known_teams={"Arsenal", "Manchester United", "Tottenham Hotspur"},
    )
    assert len(out) == 2
    assert out.loc[0, "home_team"] == "Manchester United"
    assert out.loc[0, "away_team"] == "Tottenham Hotspur"
    assert int(out.loc[0, "matchweek"]) == 14
    assert str(out.loc[0, "date"]) == "2026-12-06"
    assert pd.isna(out.loc[1, "date"])
    assert out.attrs["unmapped_teams"] == []


def test_cmd_run_executes_all_steps_and_stops_on_failure(monkeypatch):
    from types import SimpleNamespace

    from plpredict import cli

    calls = []
    monkeypatch.setattr(
        cli.subprocess, "run", lambda cmd, check=False: calls.append(cmd[0]) or SimpleNamespace(returncode=0)
    )
    monkeypatch.setattr(cli, "cmd_refresh", lambda args: calls.append("refresh") or 0)
    monkeypatch.setattr(cli, "cmd_simulate", lambda args: calls.append("simulate") or 0)
    monkeypatch.setattr(cli, "cmd_dashboard", lambda args: calls.append("dashboard") or 0)

    assert cli.main(["run"]) == 0
    assert calls[2:] == ["refresh", "simulate", "dashboard"]

    # Stops immediately if a step fails
    calls.clear()
    monkeypatch.setattr(cli, "cmd_refresh", lambda args: calls.append("refresh") or 1)
    assert cli.main(["run", "--skip-checks"]) == 1
    assert calls == ["refresh"]
