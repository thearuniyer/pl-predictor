"""Tests for the static dashboard builder, calibration, and renderer."""

import json

import pandas as pd
import pytest

from plpredict import backtest, dashboard
from tests.synthetic_data import season_in_progress_database

SEASON = 2024
MATCHES_PLAYED = 100
FIXTURES_REMAINING = 380 - MATCHES_PLAYED


@pytest.fixture(scope="module")
def dashboard_data():
    connection, _ = season_in_progress_database()
    return dashboard.build_dashboard_data(
        connection, season=SEASON, n_sims=200, include_backtest=True
    )


def test_calibration_bins():
    predictions = pd.DataFrame(
        [
            {"p_home": 0.8, "p_draw": 0.1, "p_away": 0.1, "result": "H"},
            {"p_home": 0.8, "p_draw": 0.1, "p_away": 0.1, "result": "H"},
            {"p_home": 0.1, "p_draw": 0.2, "p_away": 0.7, "result": "A"},
        ]
    )
    calibration = backtest.calibration_bins(predictions, n_bins=5)
    assert calibration["n_outcomes"] == 9  # three outcomes (H, D, A) for each of three matches
    assert sum(bin_["count"] for bin_ in calibration["bins"]) == 9
    assert 0.0 <= calibration["ece"] <= 1.0


def test_dashboard_meta_and_tables_describe_the_season_so_far(dashboard_data):
    assert dashboard_data["meta"]["season"] == SEASON
    assert dashboard_data["meta"]["matches_played"] == MATCHES_PLAYED
    assert dashboard_data["meta"]["fixtures_remaining"] == FIXTURES_REMAINING
    assert len(dashboard_data["standings"]) == 20
    assert len(dashboard_data["fixtures"]) == FIXTURES_REMAINING


def test_only_the_scheduled_fixture_has_a_date(dashboard_data):
    dates = [fixture["date"] for fixture in dashboard_data["fixtures"]]
    assert [date for date in dates if date is not None] == ["2024-12-07"]


def test_backtest_sections_cover_the_matches_played(dashboard_data):
    assert dashboard_data["calibration"]["model"]["n_outcomes"] == 3 * MATCHES_PLAYED
    assert dashboard_data["track_record"]["summary"]["n"] == MATCHES_PLAYED
    assert len(dashboard_data["track_record"]["matches"]) == MATCHES_PLAYED


def test_render_writes_the_site_files_and_data(dashboard_data, tmp_path):
    output_dir = tmp_path / "docs"
    index_path = dashboard.render_dashboard(dashboard_data, out_dir=output_dir)

    assert index_path.exists()
    for filename in ("index.html", "styles.css", "app.js", "data.json"):
        assert (output_dir / filename).exists()
    written = json.loads((output_dir / "data.json").read_text(encoding="utf-8"))
    assert written["meta"]["season_label"] == "2024/25"


def test_cumulative_skill_is_positive_for_confident_correct_forecasts():
    history = pd.DataFrame(
        {"date": ["2023-01-01"] * 6, "result": ["H", "D", "A", "H", "D", "A"]}
    )
    dates = pd.date_range("2024-01-01", periods=4)
    preds = pd.DataFrame(
        {
            "date": dates,
            "home_team": list("abcd"),
            "result": ["H", "H", "H", "H"],
            "p_home": 0.9,
            "p_draw": 0.07,
            "p_away": 0.03,
        }
    )
    skill = backtest.cumulative_skill(preds, history)
    assert len(skill) == len(preds)
    assert (skill > 0).all()


def test_track_record_skill_series_ends_at_the_last_match(dashboard_data):
    skill = dashboard_data["track_record"]["skill"]
    counts = [point["n"] for point in skill]
    assert counts == sorted(set(counts))
    assert counts[-1] == MATCHES_PLAYED
    assert len(skill) <= dashboard.SKILL_SERIES_MAX_POINTS + 1


def test_rendered_site_versions_its_assets_and_asks_browsers_to_revalidate(
    dashboard_data, tmp_path
):
    index = dashboard.render_dashboard(dashboard_data, tmp_path)
    html = index.read_text(encoding="utf-8")
    assert "styles.css?v=" in html
    assert "app.js?v=" in html
    assert "no-cache" in (tmp_path / "_headers").read_text(encoding="utf-8")


def test_rendered_site_ships_the_link_preview_image_its_meta_tags_point_to(
    dashboard_data, tmp_path
):
    index = dashboard.render_dashboard(dashboard_data, tmp_path)
    assert "og-image.png" in index.read_text(encoding="utf-8")
    assert (tmp_path / "og-image.png").is_file()


def test_rendered_modules_import_each_other_with_the_site_version(dashboard_data, tmp_path):
    dashboard.render_dashboard(dashboard_data, tmp_path)
    version = dashboard._site_version()
    assert f'from "./js/charts.js?v={version}"' in (tmp_path / "app.js").read_text("utf-8")
    track = (tmp_path / "js" / "track.js").read_text("utf-8")
    assert f'from "./state.js?v={version}"' in track
