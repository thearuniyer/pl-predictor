"""Tests for the static dashboard builder, calibration, and renderer."""

import json

import pandas as pd

from plpredict import backtest, dashboard, storage
from tests.test_model import synthetic_league


def test_calibration_bins():
    preds = pd.DataFrame(
        [
            {"p_home": 0.8, "p_draw": 0.1, "p_away": 0.1, "result": "H"},
            {"p_home": 0.8, "p_draw": 0.1, "p_away": 0.1, "result": "H"},
            {"p_home": 0.1, "p_draw": 0.2, "p_away": 0.7, "result": "A"},
        ]
    )
    cal = backtest.calibration_bins(preds, n_bins=5)
    assert cal["n_outcomes"] == 9
    assert sum(b["count"] for b in cal["bins"]) == 9
    assert 0.0 <= cal["ece"] <= 1.0


def test_build_and_render_dashboard(tmp_path):
    df, teams, _, _ = synthetic_league(n_seasons=2, seed=42, first_season=2023, truncate_last=100)
    con = storage.connect(":memory:")
    storage.upsert_matches(con, df)
    sched = pd.DataFrame(
        [
            {
                "season": 2024,
                "matchweek": 15,
                "kickoff_utc": "2024-12-07T15:00:00Z",
                "date": pd.Timestamp("2024-12-07").date(),
                "home_team": teams[0],
                "away_team": teams[1],
            }
        ]
    )
    storage.replace_table(con, "fixtures", sched)

    data = dashboard.build_dashboard_data(
        con,
        season=2024,
        n_sims=200,
        include_backtest=True,
    )
    assert data["meta"]["season"] == 2024
    assert data["meta"]["matches_played"] == 100
    assert data["meta"]["fixtures_remaining"] == 280
    assert len(data["standings"]) == 20
    assert len(data["fixtures"]) == 280
    scheduled_dates = [f["date"] for f in data["fixtures"] if f["date"] is not None]
    assert scheduled_dates == ["2024-12-07"]
    assert data["calibration"]["model"]["n_outcomes"] == 300
    assert data["track_record"]["summary"]["n"] == 100
    assert len(data["track_record"]["matches"]) == 100

    out_dir = tmp_path / "docs"
    index = dashboard.render_dashboard(data, out_dir=out_dir)
    assert index.exists()
    for fname in ("index.html", "styles.css", "app.js", "data.json"):
        assert (out_dir / fname).exists()

    loaded = json.loads((out_dir / "data.json").read_text(encoding="utf-8"))
    assert loaded["meta"]["season_label"] == "2024/25"
