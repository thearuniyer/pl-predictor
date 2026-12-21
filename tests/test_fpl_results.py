"""The FPL fast lane: finished results that arrive before football-data.co.uk updates."""

from types import SimpleNamespace

import duckdb
import pandas as pd

from plpredict import checks, clean, cli, storage
from tests.synthetic_data import result_letter

TEAMS = [
    {"id": 1, "name": "Arsenal"},
    {"id": 2, "name": "Chelsea"},
    {"id": 3, "name": "Brighton"},
    {"id": 4, "name": "Wolves"},
]


def fpl_fixture(
    home, away, hg, ag, kickoff="2026-08-22T14:00:00Z", finished=True, provisional=None
):
    return {
        "event": 1,
        "kickoff_time": kickoff,
        "team_h": home,
        "team_a": away,
        "team_h_score": hg,
        "team_a_score": ag,
        "finished": finished,
        "finished_provisional": finished if provisional is None else provisional,
    }


def results_frame(*rows):
    """rows: (date, home, away, home_goals, away_goals) -> canonical match frame."""
    return pd.DataFrame(
        [
            {
                "date": pd.Timestamp(date).date(),
                "season": 2026,
                "home_team": home,
                "away_team": away,
                "home_goals": home_goals,
                "away_goals": away_goals,
                "result": result_letter(home_goals, away_goals),
            }
            for date, home, away, home_goals, away_goals in rows
        ],
        columns=clean.MATCH_COLUMNS,
    )


def pairings_in(frame):
    return [(row.home_team, row.away_team) for row in frame.itertuples()]


def source_by_pairing(connection):
    """{(home, away): 'football-data' or 'fpl'} for every stored match."""
    rows = connection.execute("SELECT home_team, away_team, source FROM matches").fetchall()
    return {(home, away): source for home, away, source in rows}


# --- cleaning -----------------------------------------------------------------------------


def test_clean_fpl_results_keeps_only_finished_matches_with_scores():
    raw = [
        fpl_fixture(1, 2, 2, 1),
        fpl_fixture(3, 4, None, None, finished=False),  # not played
        fpl_fixture(4, 3, None, None),  # flagged finished but no score: ignore
        fpl_fixture(2, 1, 0, 0, kickoff="2026-08-29T14:00:00Z"),
    ]
    cleaned = clean.clean_fpl_results(raw, TEAMS, 2026)
    assert len(cleaned) == 2
    assert list(cleaned["result"]) == ["H", "D"]
    assert list(cleaned.columns) == clean.MATCH_COLUMNS
    assert cleaned["home_goals"].dtype.kind == "i"


def test_clean_fpl_results_accepts_matches_awaiting_fpls_final_confirmation():
    # Full time, score in, but FPL has not yet flipped `finished` (it waits for bonus points).
    awaiting = fpl_fixture(1, 2, 2, 1, finished=False, provisional=True)
    in_play = fpl_fixture(3, 4, 1, 0, finished=False, provisional=False)  # live score: not final
    cleaned = clean.clean_fpl_results([awaiting, in_play], TEAMS, 2026)
    assert pairings_in(cleaned) == [("Arsenal", "Chelsea")]


def test_clean_fpl_fixtures_leaves_out_matches_that_have_reached_full_time():
    awaiting = fpl_fixture(1, 2, 2, 1, finished=False, provisional=True)
    upcoming = fpl_fixture(3, 4, None, None, finished=False, provisional=False)
    cleaned = clean.clean_fpl_fixtures([awaiting, upcoming], TEAMS, 2026)
    assert pairings_in(cleaned) == [("Brighton and Hove Albion", "Wolverhampton Wanderers")]


def test_clean_fpl_results_maps_names_and_reports_unmapped_clubs():
    cleaned = clean.clean_fpl_results(
        [fpl_fixture(3, 4, 1, 3)], TEAMS, 2026, known_teams={"Arsenal", "Brighton and Hove Albion"}
    )
    assert cleaned.loc[0, "home_team"] == "Brighton and Hove Albion"
    assert cleaned.loc[0, "away_team"] == "Wolverhampton Wanderers"
    assert cleaned.loc[0, "result"] == "A"
    assert cleaned.attrs["unmapped_teams"] == ["Wolverhampton Wanderers"]


def test_clean_fpl_results_uses_the_uk_date_not_the_utc_date():
    # 23:30 UTC in August is 00:30 the next day in London (British Summer Time).
    cleaned = clean.clean_fpl_results(
        [fpl_fixture(1, 2, 1, 0, kickoff="2026-08-22T23:30:00Z")], TEAMS, 2026
    )
    assert str(cleaned.loc[0, "date"]) == "2026-08-23"
    # In winter UK time equals UTC, so the date is unchanged.
    cleaned = clean.clean_fpl_results(
        [fpl_fixture(1, 2, 1, 0, kickoff="2026-12-06T23:30:00Z")], TEAMS, 2026
    )
    assert str(cleaned.loc[0, "date"]) == "2026-12-06"


def test_clean_fpl_results_ignores_fixtures_outside_the_season_window():
    raw = [
        fpl_fixture(1, 2, 1, 0, kickoff="2026-05-23T15:00:00Z"),  # last season's finale
        fpl_fixture(1, 2, 3, 3, kickoff="2027-05-22T15:00:00Z"),  # this season's finale
    ]
    cleaned = clean.clean_fpl_results(raw, TEAMS, 2026)
    assert [str(d) for d in cleaned["date"]] == ["2027-05-22"]


def test_clean_fpl_results_skips_unknown_clubs_and_bad_dates():
    raw = [fpl_fixture(1, 99, 1, 0), fpl_fixture(1, 2, 1, 0, kickoff=None)]
    assert clean.clean_fpl_results(raw, TEAMS, 2026).empty


def test_clean_fpl_results_empty_frame_is_loadable_and_typed():
    cleaned = clean.clean_fpl_results([], TEAMS, 2026)
    assert cleaned.empty and list(cleaned.columns) == clean.MATCH_COLUMNS
    connection = storage.connect(":memory:")
    storage.replace_table(connection, "fpl_results", cleaned)
    assert storage.merge_fpl_results(connection) == 0
    assert checks.check_source_agreement(connection).ok


# --- storage ------------------------------------------------------------------------------


def test_connect_migrates_a_database_created_before_the_source_columns():
    connection = duckdb.connect(":memory:")
    connection.execute(
        """CREATE TABLE matches (date DATE NOT NULL, season INTEGER NOT NULL,
        home_team VARCHAR NOT NULL, away_team VARCHAR NOT NULL, home_goals INTEGER NOT NULL,
        away_goals INTEGER NOT NULL, result VARCHAR NOT NULL,
        PRIMARY KEY (date, home_team, away_team))"""
    )
    connection.execute(
        "INSERT INTO matches VALUES ('2026-08-22', 2026, 'Arsenal', 'Chelsea', 2, 1, 'H')"
    )
    storage._migrate_matches(connection)
    storage._migrate_matches(connection)  # running it again changes nothing
    assert connection.execute("SELECT source FROM matches").fetchall() == [("football-data",)]


def test_upsert_marks_rows_as_football_data_with_a_timestamp():
    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, results_frame(("2026-08-22", "Arsenal", "Chelsea", 2, 1)))
    source, stamp = connection.execute("SELECT source, ingested_at FROM matches").fetchall()[0]
    assert source == "football-data" and stamp is not None


def test_merge_adds_only_pairings_football_data_does_not_have():
    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, results_frame(("2026-08-22", "Arsenal", "Chelsea", 2, 1)))
    storage.replace_table(
        connection,
        "fpl_results",
        results_frame(
            ("2026-08-22", "Arsenal", "Chelsea", 2, 1),
            ("2026-08-23", "Brighton", "Wolves", 0, 0),
        ),
    )
    assert storage.merge_fpl_results(connection) == 1
    assert source_by_pairing(connection) == {
        ("Arsenal", "Chelsea"): "football-data",
        ("Brighton", "Wolves"): "fpl",
    }


def test_merge_is_idempotent_and_picks_up_fpl_corrections():
    connection = storage.connect(":memory:")
    storage.replace_table(
        connection, "fpl_results", results_frame(("2026-08-23", "Brighton", "Wolves", 0, 0))
    )
    storage.merge_fpl_results(connection)
    storage.merge_fpl_results(connection)
    assert connection.execute("SELECT COUNT(*) FROM matches").fetchall() == [(1,)]

    storage.replace_table(
        connection, "fpl_results", results_frame(("2026-08-23", "Brighton", "Wolves", 1, 0))
    )
    storage.merge_fpl_results(connection)
    assert connection.execute("SELECT home_goals, result FROM matches").fetchall() == [(1, "H")]


def test_merge_without_an_fpl_table_does_nothing():
    connection = storage.connect(":memory:")
    assert storage.merge_fpl_results(connection) == 0


def test_football_data_replaces_the_fpl_row_even_when_the_dates_differ():
    connection = storage.connect(":memory:")
    storage.replace_table(
        connection, "fpl_results", results_frame(("2026-08-22", "Arsenal", "Chelsea", 2, 1))
    )
    storage.merge_fpl_results(connection)
    # football-data dates the same match a day later (say it was moved).
    storage.upsert_matches(connection, results_frame(("2026-08-23", "Arsenal", "Chelsea", 2, 1)))
    rows = connection.execute("SELECT date, source FROM matches").fetchall()
    assert [(str(d), s) for d, s in rows] == [("2026-08-23", "football-data")]
    assert checks.check_duplicate_fixtures(connection).ok


def test_merge_never_overwrites_a_football_data_row():
    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, results_frame(("2026-08-22", "Arsenal", "Chelsea", 2, 1)))
    storage.replace_table(
        connection, "fpl_results", results_frame(("2026-08-22", "Arsenal", "Chelsea", 5, 0))
    )
    storage.merge_fpl_results(connection)
    assert connection.execute("SELECT home_goals, source FROM matches").fetchall() == [
        (2, "football-data")
    ]


def test_a_club_named_differently_by_each_source_is_one_club():
    # football-data says "Coventry"; the FPL feed says "Coventry City". They must be one club,
    # otherwise the season has 21 clubs and the FPL copy of every match looks provisional.
    football_data = clean.clean_footballdata(
        pd.DataFrame(
            [["22/08/2026", "Arsenal", "Coventry", 3, 0, "H"]],
            columns=["Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"],
        ),
        2026,
    )
    teams = [{"id": 1, "name": "Arsenal"}, {"id": 2, "name": "Coventry City"}]
    fpl = clean.clean_fpl_results(
        [fpl_fixture(1, 2, 3, 0)], teams, 2026, known_teams=set(football_data["home_team"])
    )
    assert set(football_data["away_team"]) == set(fpl["away_team"]) == {"Coventry City"}

    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, football_data)
    storage.replace_table(connection, "fpl_results", fpl)
    assert storage.merge_fpl_results(connection) == 0  # nothing is provisional


def test_reloading_a_season_removes_rows_the_source_no_longer_reports():
    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, results_frame(("2026-08-22", "Arsenal", "Coventry", 3, 0)))
    # The same match, now under the corrected club name.
    storage.upsert_matches(
        connection, results_frame(("2026-08-22", "Arsenal", "Coventry City", 3, 0))
    )
    assert source_by_pairing(connection) == {("Arsenal", "Coventry City"): "football-data"}


def test_reloading_one_season_leaves_other_seasons_and_fpl_rows_alone():
    connection = storage.connect(":memory:")
    old_season = results_frame(("2025-08-16", "Arsenal", "Chelsea", 1, 0))
    old_season["season"] = 2025
    storage.upsert_matches(connection, old_season)
    storage.replace_table(
        connection, "fpl_results", results_frame(("2026-08-23", "Brighton", "Wolves", 0, 0))
    )
    storage.merge_fpl_results(connection)
    storage.upsert_matches(connection, results_frame(("2026-08-22", "Arsenal", "Chelsea", 2, 1)))
    assert connection.execute("SELECT COUNT(*) FROM matches").fetchall() == [(3,)]
    assert source_by_pairing(connection)[("Brighton", "Wolves")] == "fpl"


# --- cross-source check -------------------------------------------------------------------


def test_source_agreement_passes_when_no_fpl_results_have_been_loaded():
    assert checks.check_source_agreement(storage.connect(":memory:")).ok


def test_source_agreement_passes_when_scores_match_and_flags_when_they_differ():
    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, results_frame(("2026-08-22", "Arsenal", "Chelsea", 2, 1)))
    storage.replace_table(
        connection, "fpl_results", results_frame(("2026-08-22", "Arsenal", "Chelsea", 2, 1))
    )
    assert checks.check_source_agreement(connection).ok

    storage.replace_table(
        connection, "fpl_results", results_frame(("2026-08-22", "Arsenal", "Chelsea", 2, 2))
    )
    result = checks.check_source_agreement(connection)
    assert not result.ok
    assert "FPL says 2-2, football-data says 2-1" in result.problems[0]


def test_source_agreement_ignores_fpl_only_rows():
    connection = storage.connect(":memory:")
    storage.replace_table(
        connection, "fpl_results", results_frame(("2026-08-23", "Brighton", "Wolves", 0, 0))
    )
    storage.merge_fpl_results(connection)
    assert checks.check_source_agreement(connection).ok


# --- the refresh command, end to end ------------------------------------------------------


def refresh_args(db, **overrides):
    values = {
        "db": str(db),
        "from_season": 2026,
        "force": False,
        "with_spi": False,
        "no_fixtures": False,
        "no_fpl_results": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def patch_sources(monkeypatch, fpl_fixtures, fpl_error=None):
    football_data = pd.DataFrame(
        [["22/08/2026", "Arsenal", "Chelsea", 2, 1, "H"]],
        columns=["Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"],
    )
    monkeypatch.setattr(cli, "current_season_start", lambda today=None: 2026)
    monkeypatch.setattr(
        cli.ingest, "load_footballdata_season", lambda year, refresh=False: football_data
    )

    def load_fixtures(refresh=False):
        if fpl_error:
            raise RuntimeError(fpl_error)
        return fpl_fixtures

    monkeypatch.setattr(cli.ingest, "load_fpl_bootstrap", lambda refresh=False: {"teams": TEAMS})
    monkeypatch.setattr(cli.ingest, "load_fpl_fixtures", load_fixtures)


def test_refresh_adds_fpl_results_that_football_data_does_not_have_yet(
    monkeypatch, tmp_path, capsys
):
    patch_sources(
        monkeypatch,
        [
            fpl_fixture(1, 2, 2, 1),
            fpl_fixture(
                3, 4, 0, 0, kickoff="2026-08-23T14:00:00Z", finished=False, provisional=True
            ),
        ],
    )
    db = tmp_path / "test.duckdb"
    assert cli.cmd_refresh(refresh_args(db)) == 0
    printed = capsys.readouterr().out
    expected_summary = (
        "fpl results: 2 finished matches this season (1 awaiting FPL's final bonus-points check)"
    )
    assert expected_summary in printed
    assert "1 not yet in football-data (provisional)" in printed
    connection = storage.connect(db)
    assert source_by_pairing(connection) == {
        ("Arsenal", "Chelsea"): "football-data",
        ("Brighton and Hove Albion", "Wolverhampton Wanderers"): "fpl",
    }


def test_refresh_fails_the_quality_gate_when_the_sources_disagree(monkeypatch, tmp_path, capsys):
    patch_sources(monkeypatch, [fpl_fixture(1, 2, 3, 1)])  # football-data says 2-1
    assert cli.cmd_refresh(refresh_args(tmp_path / "test.duckdb")) == 1
    assert "[FAIL] source_agreement" in capsys.readouterr().out


def test_refresh_skips_fpl_results_with_the_flag(monkeypatch, tmp_path):
    patch_sources(monkeypatch, [fpl_fixture(3, 4, 0, 0, kickoff="2026-08-23T14:00:00Z")])
    db = tmp_path / "test.duckdb"
    assert cli.cmd_refresh(refresh_args(db, no_fpl_results=True)) == 0
    connection = storage.connect(db)
    assert set(source_by_pairing(connection).values()) == {"football-data"}


def test_refresh_still_succeeds_when_the_fpl_feed_is_down(monkeypatch, tmp_path, capsys):
    patch_sources(monkeypatch, [], fpl_error="connection refused")
    db = tmp_path / "test.duckdb"
    assert cli.cmd_refresh(refresh_args(db)) == 0
    assert "fpl feed: SKIPPED (connection refused)" in capsys.readouterr().err
    assert set(source_by_pairing(storage.connect(db)).values()) == {"football-data"}
