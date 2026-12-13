"""Static dashboard data builder and site generator."""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

import duckdb
import pandas as pd

from . import backtest, model, simulate, storage

STATIC_DIR = Path(__file__).parent / "static"


def _current_standings(played: pd.DataFrame, teams: list[str]) -> dict[str, dict]:
    """Aggregate matches played, W/D/L, goals, goal difference, and points per club."""
    stats = {
        team: {"mp": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0, "gd": 0, "pts": 0}
        for team in teams
    }
    for match in played.itertuples(index=False):
        if match.home_team not in stats or match.away_team not in stats:
            continue
        home_stats = stats[match.home_team]
        away_stats = stats[match.away_team]
        home_goals, away_goals = int(match.home_goals), int(match.away_goals)

        home_stats["mp"] += 1
        away_stats["mp"] += 1
        home_stats["gf"] += home_goals
        home_stats["ga"] += away_goals
        away_stats["gf"] += away_goals
        away_stats["ga"] += home_goals

        if home_goals > away_goals:
            home_stats["w"] += 1
            home_stats["pts"] += 3
            away_stats["l"] += 1
        elif home_goals < away_goals:
            away_stats["w"] += 1
            away_stats["pts"] += 3
            home_stats["l"] += 1
        else:
            home_stats["d"] += 1
            away_stats["d"] += 1
            home_stats["pts"] += 1
            away_stats["pts"] += 1

    for team_stats in stats.values():
        team_stats["gd"] = team_stats["gf"] - team_stats["ga"]
    return stats


def _remaining_fixtures(
    fitted: model.DixonColes,
    played: pd.DataFrame,
    teams: list[str],
    season: int,
    scheduled_fixtures: pd.DataFrame | None = None,
) -> list[dict]:
    """Build expected goals and H/D/A probabilities for every unplayed pairing."""
    schedule_lookup: dict[tuple[str, str], dict] = {}
    if scheduled_fixtures is not None and not scheduled_fixtures.empty:
        season_sched = scheduled_fixtures[scheduled_fixtures["season"] == season]
        for row in season_sched.itertuples(index=False):
            mw = int(row.matchweek) if pd.notna(row.matchweek) else None
            date_str = str(pd.Timestamp(row.date).date()) if pd.notna(row.date) else None
            kickoff = row.kickoff_utc if pd.notna(row.kickoff_utc) else None
            schedule_lookup[(row.home_team, row.away_team)] = {
                "matchweek": mw,
                "date": date_str,
                "kickoff_utc": kickoff,
            }

    played_pairs = {(match.home_team, match.away_team) for match in played.itertuples(index=False)}
    fixtures = []
    for home in teams:
        for away in teams:
            if home == away or (home, away) in played_pairs:
                continue
            home_xg, away_xg = fitted.expected_goals(home, away)
            p_home, p_draw, p_away = fitted.outcome_probs(home, away)
            sched = schedule_lookup.get((home, away), {})
            fixtures.append(
                {
                    "home": home,
                    "away": away,
                    "date": sched.get("date"),
                    "kickoff_utc": sched.get("kickoff_utc"),
                    "matchweek": sched.get("matchweek"),
                    "xg_home": round(home_xg, 2),
                    "xg_away": round(away_xg, 2),
                    "p_home": round(p_home, 4),
                    "p_draw": round(p_draw, 4),
                    "p_away": round(p_away, 4),
                }
            )
    fixtures.sort(key=lambda f: (f["date"] is None, f["kickoff_utc"] or "", f["home"], f["away"]))
    return fixtures


def _score_season_comparison(
    preds: pd.DataFrame,
    matches: pd.DataFrame,
    spi: pd.DataFrame | None,
    season: int,
) -> dict:
    """Compare model, climatology, and (if overlapping) 538 SPI for one season."""
    if spi is not None and not spi.empty:
        try:
            table = backtest.compare(preds, matches, spi)
        except ValueError:
            table = backtest.compare(preds, matches, None)
    else:
        table = backtest.compare(preds, matches, None)

    models_summary = {
        name: {
            "brier": round(float(table.loc[name, "brier"]), 4),
            "rps": round(float(table.loc[name, "rps"]), 4),
            "log_loss": round(float(table.loc[name, "log_loss"]), 4),
        }
        for name in table.index
    }
    return {
        "season": season,
        "label": f"{season}/{(season + 1) % 100:02d}",
        "n": int(table.loc["plpredict model", "n"]),
        "models": models_summary,
    }


def _compute_calibration(all_preds: list[pd.DataFrame], spi: pd.DataFrame | None) -> dict:
    """Compute reliability bins for the model and (where matched) 538 SPI."""
    if not all_preds:
        return {"model": None, "spi": None}

    combined = pd.concat(all_preds, ignore_index=True)
    cal_model = backtest.calibration_bins(combined)
    cal_spi = None

    if spi is not None and not spi.empty:
        merged = combined.merge(
            spi[["season", "home_team", "away_team", "prob1", "probtie", "prob2"]],
            on=["season", "home_team", "away_team"],
            how="inner",
        )
        if not merged.empty:
            cal_spi = backtest.calibration_bins(merged, p_cols=("prob1", "probtie", "prob2"))

    return {"model": cal_model, "spi": cal_spi}


def _backtest_summary(
    matches: pd.DataFrame,
    spi: pd.DataFrame | None,
    refit_days: int = 28,
    half_life_days: float = 365.0,
    ridge: float = 1.0,
) -> tuple[list[dict], dict, dict[int, pd.DataFrame]]:
    """Run walk-forward backtests across all seasons with prior training history."""
    seasons = sorted(int(season) for season in matches["season"].unique())
    if len(seasons) < 2:
        return [], {"model": None, "spi": None}, {}

    rows = []
    all_preds: list[pd.DataFrame] = []
    preds_by_season: dict[int, pd.DataFrame] = {}

    for season in seasons[1:]:
        preds = backtest.walk_forward(
            matches,
            season,
            refit_days=refit_days,
            half_life_days=half_life_days,
            ridge=ridge,
        )
        if preds.empty:
            continue
        preds_by_season[season] = preds
        all_preds.append(preds)
        rows.append(_score_season_comparison(preds, matches, spi, season))

    return rows, _compute_calibration(all_preds, spi), preds_by_season


def _build_track_record(
    matches: pd.DataFrame,
    season: int,
    preds: pd.DataFrame | None = None,
    half_life_days: float = 365.0,
    ridge: float = 1.0,
) -> dict:
    """Score match-by-match out-of-sample predictions against actual results for `season`."""
    if preds is None:
        try:
            preds = backtest.walk_forward(
                matches, season, half_life_days=half_life_days, ridge=ridge
            )
        except ValueError:
            preds = pd.DataFrame()
    if preds.empty:
        return {"summary": {"n": 0, "hits": 0, "accuracy": 0.0}, "matches": []}

    season_matches = matches[matches["season"] == season].copy()
    season_matches["date"] = pd.to_datetime(season_matches["date"])
    preds_df = preds.copy()
    preds_df["date"] = pd.to_datetime(preds_df["date"])

    merged = preds_df.merge(
        season_matches[["date", "home_team", "away_team", "home_goals", "away_goals"]],
        on=["date", "home_team", "away_team"],
        how="left",
    ).sort_values(["date", "home_team"], ascending=[False, True])

    items = []
    hits = 0
    for row in merged.itertuples(index=False):
        probs = {"H": float(row.p_home), "D": float(row.p_draw), "A": float(row.p_away)}
        top_pick = max(probs, key=probs.__getitem__)
        hit = top_pick == row.result
        hits += int(hit)
        items.append(
            {
                "date": str(pd.Timestamp(row.date).date()),
                "home": row.home_team,
                "away": row.away_team,
                "home_goals": int(row.home_goals) if pd.notna(row.home_goals) else None,
                "away_goals": int(row.away_goals) if pd.notna(row.away_goals) else None,
                "result": row.result,
                "p_home": round(probs["H"], 4),
                "p_draw": round(probs["D"], 4),
                "p_away": round(probs["A"], 4),
                "top_pick": top_pick,
                "hit": hit,
            }
        )

    scores = backtest.score(preds)
    total = len(items)
    return {
        "summary": {
            "n": total,
            "hits": hits,
            "accuracy": round(hits / total, 4) if total else 0.0,
            "brier": round(scores["brier"], 4),
            "rps": round(scores["rps"], 4),
            "log_loss": round(scores["log_loss"], 4),
        },
        "matches": items,
    }


def _build_standings_rows(
    sim_df: pd.DataFrame,
    standings: dict[str, dict],
    fitted: model.DixonColes,
) -> list[dict]:
    """Merge current league standings, model ratings, and Monte Carlo probabilities."""
    rows = []
    for sim_row in sim_df.itertuples(index=False):
        club = standings[sim_row.team]
        attack = fitted.attack.get(sim_row.team, fitted.default_attack)
        defence = fitted.defence.get(sim_row.team, fitted.default_defence)
        rows.append(
            {
                "team": sim_row.team,
                "mp": club["mp"],
                "w": club["w"],
                "d": club["d"],
                "l": club["l"],
                "gf": club["gf"],
                "ga": club["ga"],
                "gd": club["gd"],
                "pts": club["pts"],
                "attack": round(attack, 3),
                "defence": round(defence, 3),
                "rating": round(attack + defence, 3),
                "exp_points": float(sim_row.exp_points),
                "exp_position": float(sim_row.exp_position),
                "p_title": round(float(sim_row.p_title), 4),
                "p_top4": round(float(sim_row.p_top4), 4),
                "p_relegation": round(float(sim_row.p_relegation), 4),
            }
        )
    return rows


def build_dashboard_data(
    con: duckdb.DuckDBPyConnection,
    season: int,
    n_sims: int = 10_000,
    half_life_days: float = 365.0,
    ridge: float = 1.0,
    include_backtest: bool = True,
) -> dict:
    """Compute forecast table, remaining fixtures, ratings, calibration, and track record."""
    matches = storage.load_matches(con)
    played = matches[matches["season"] == season]
    teams = sorted(set(played["home_team"]) | set(played["away_team"]))
    if len(teams) < 4:
        raise ValueError(f"only {len(teams)} teams found for season {season}")

    fitted = model.fit(matches, half_life_days=half_life_days, ridge=ridge)
    sim_df = simulate.simulate_season(fitted, played, teams, n_sims=n_sims)
    standings = _current_standings(played, teams)
    table_rows = _build_standings_rows(sim_df, standings, fitted)
    scheduled_fixtures = storage.load_table_if_exists(con, "fixtures")
    fixtures = _remaining_fixtures(
        fitted, played, teams, season=season, scheduled_fixtures=scheduled_fixtures
    )

    spi = storage.load_table_if_exists(con, "spi_pl")
    if include_backtest:
        bt_rows, cal_data, preds_by_season = _backtest_summary(
            matches, spi, half_life_days=half_life_days, ridge=ridge
        )
        track = _build_track_record(
            matches,
            season,
            preds=preds_by_season.get(season),
            half_life_days=half_life_days,
            ridge=ridge,
        )
    else:
        bt_rows, cal_data = [], {"model": None, "spi": None}
        track = _build_track_record(
            matches, season, half_life_days=half_life_days, ridge=ridge
        )

    last_date = str(pd.to_datetime(matches["date"]).max().date())
    return {
        "meta": {
            "season": season,
            "season_label": f"{season}/{(season + 1) % 100:02d}",
            "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "last_match_date": last_date,
            "matches_played": len(played),
            "fixtures_remaining": int(sim_df.attrs.get("fixtures_remaining", len(fixtures))),
            "n_sims": n_sims,
            "home_adv": round(fitted.home_adv, 3),
            "rho": round(fitted.rho, 3),
            "half_life_days": half_life_days,
        },
        "standings": table_rows,
        "fixtures": fixtures,
        "backtest": bt_rows,
        "calibration": cal_data,
        "track_record": track,
    }


def render_dashboard(data: dict, out_dir: Path | str = "docs") -> Path:
    """Write the static HTML, CSS, JavaScript modules and data.json into `out_dir`."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for asset in ("index.html", "styles.css", "app.js"):
        shutil.copy2(STATIC_DIR / asset, out / asset)
    # The JavaScript modules: replace the folder so a module removed from static/ cannot linger.
    shutil.rmtree(out / "js", ignore_errors=True)
    shutil.copytree(STATIC_DIR / "js", out / "js")
    (out / "data.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return out / "index.html"
