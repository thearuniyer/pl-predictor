"""Static dashboard data builder and site generator."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
from pathlib import Path

import duckdb
import pandas as pd

from . import backtest, model, simulate, storage

STATIC_DIR = Path(__file__).parent / "static"


HOME_WIN_POINTS = 3
DRAW_POINTS = 1
MIN_TEAMS_FOR_DASHBOARD = 4
EMPTY_CALIBRATION = {"model": None, "spi": None}


def _season_label(season: int) -> str:
    return f"{season}/{(season + 1) % 100:02d}"


def _empty_club_record() -> dict[str, int]:
    return {"mp": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0, "gd": 0, "pts": 0}


def _record_win(winner: dict[str, int], loser: dict[str, int]) -> None:
    winner["w"] += 1
    winner["pts"] += HOME_WIN_POINTS
    loser["l"] += 1


def _record_draw(home: dict[str, int], away: dict[str, int]) -> None:
    for club in (home, away):
        club["d"] += 1
        club["pts"] += DRAW_POINTS


def _record_match(home: dict[str, int], away: dict[str, int], home_goals: int, away_goals: int):
    home["mp"] += 1
    away["mp"] += 1
    home["gf"] += home_goals
    home["ga"] += away_goals
    away["gf"] += away_goals
    away["ga"] += home_goals

    if home_goals > away_goals:
        _record_win(winner=home, loser=away)
    elif home_goals < away_goals:
        _record_win(winner=away, loser=home)
    else:
        _record_draw(home, away)


def _current_standings(played: pd.DataFrame, teams: list[str]) -> dict[str, dict]:
    """Aggregate matches played, W/D/L, goals, goal difference, and points per club."""
    records = {team: _empty_club_record() for team in teams}
    for match in played.itertuples(index=False):
        if match.home_team not in records or match.away_team not in records:
            continue
        _record_match(
            records[match.home_team],
            records[match.away_team],
            int(match.home_goals),
            int(match.away_goals),
        )
    for record in records.values():
        record["gd"] = record["gf"] - record["ga"]
    return records


def _schedule_lookup(
    scheduled_fixtures: pd.DataFrame | None, season: int
) -> dict[tuple[str, str], dict]:
    """(home, away) -> matchweek, date and kickoff time, for this season's scheduled fixtures."""
    if scheduled_fixtures is None or scheduled_fixtures.empty:
        return {}

    lookup = {}
    this_season = scheduled_fixtures[scheduled_fixtures["season"] == season]
    for row in this_season.itertuples(index=False):
        lookup[(row.home_team, row.away_team)] = {
            "matchweek": int(row.matchweek) if pd.notna(row.matchweek) else None,
            "date": str(pd.Timestamp(row.date).date()) if pd.notna(row.date) else None,
            "kickoff_utc": row.kickoff_utc if pd.notna(row.kickoff_utc) else None,
        }
    return lookup


def _fixture_sort_key(fixture: dict) -> tuple:
    """Dated fixtures first, in kickoff order; undated ones last."""
    return (
        fixture["date"] is None,
        fixture["kickoff_utc"] or "",
        fixture["home"],
        fixture["away"],
    )


def _remaining_fixtures(
    fitted: model.DixonColes,
    played: pd.DataFrame,
    teams: list[str],
    season: int,
    scheduled_fixtures: pd.DataFrame | None = None,
) -> list[dict]:
    """Build expected goals and H/D/A probabilities for every unplayed pairing."""
    schedule = _schedule_lookup(scheduled_fixtures, season)
    played_pairs = {(match.home_team, match.away_team) for match in played.itertuples(index=False)}

    fixtures = []
    for home in teams:
        for away in teams:
            if home == away or (home, away) in played_pairs:
                continue
            home_xg, away_xg = fitted.expected_goals(home, away)
            p_home, p_draw, p_away = fitted.outcome_probs(home, away)
            when = schedule.get((home, away), {})
            fixtures.append(
                {
                    "home": home,
                    "away": away,
                    "date": when.get("date"),
                    "kickoff_utc": when.get("kickoff_utc"),
                    "matchweek": when.get("matchweek"),
                    "xg_home": round(home_xg, 2),
                    "xg_away": round(away_xg, 2),
                    "p_home": round(p_home, 4),
                    "p_draw": round(p_draw, 4),
                    "p_away": round(p_away, 4),
                }
            )
    fixtures.sort(key=_fixture_sort_key)
    return fixtures


def _compare_with_538_if_possible(
    preds: pd.DataFrame, matches: pd.DataFrame, spi: pd.DataFrame | None
) -> pd.DataFrame:
    """Score table with 538 included when it overlaps this season, without it otherwise."""
    has_spi = spi is not None and not spi.empty
    if not has_spi:
        return backtest.compare(preds, matches, None)
    try:
        return backtest.compare(preds, matches, spi)
    except ValueError:
        return backtest.compare(preds, matches, None)


def _score_season_comparison(
    preds: pd.DataFrame,
    matches: pd.DataFrame,
    spi: pd.DataFrame | None,
    season: int,
) -> dict:
    """Compare model, climatology, and (if overlapping) 538 SPI for one season."""
    table = _compare_with_538_if_possible(preds, matches, spi)
    scores_by_model = {
        name: {
            "brier": round(float(table.loc[name, "brier"]), 4),
            "rps": round(float(table.loc[name, "rps"]), 4),
            "log_loss": round(float(table.loc[name, "log_loss"]), 4),
        }
        for name in table.index
    }
    return {
        "season": season,
        "label": _season_label(season),
        "n": int(table.loc["plpredict model", "n"]),
        "models": scores_by_model,
    }


def _compute_calibration(all_preds: list[pd.DataFrame], spi: pd.DataFrame | None) -> dict:
    """Compute reliability bins for the model and (where matched) 538 SPI."""
    if not all_preds:
        return dict(EMPTY_CALIBRATION)

    combined = pd.concat(all_preds, ignore_index=True)
    model_bins = backtest.calibration_bins(combined)
    if spi is None or spi.empty:
        return {"model": model_bins, "spi": None}

    spi_columns = ["season", "home_team", "away_team", "prob1", "probtie", "prob2"]
    with_538 = combined.merge(
        spi[spi_columns], on=["season", "home_team", "away_team"], how="inner"
    )
    if with_538.empty:
        return {"model": model_bins, "spi": None}

    spi_bins = backtest.calibration_bins(with_538, p_cols=("prob1", "probtie", "prob2"))
    return {"model": model_bins, "spi": spi_bins}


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
        return [], dict(EMPTY_CALIBRATION), {}

    season_rows = []
    preds_by_season: dict[int, pd.DataFrame] = {}
    for season in seasons[1:]:  # the first season has no earlier data to train on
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
        season_rows.append(_score_season_comparison(preds, matches, spi, season))

    calibration = _compute_calibration(list(preds_by_season.values()), spi)
    return season_rows, calibration, preds_by_season


def _walk_forward_or_empty(
    matches: pd.DataFrame, season: int, half_life_days: float, ridge: float
) -> pd.DataFrame:
    try:
        return backtest.walk_forward(matches, season, half_life_days=half_life_days, ridge=ridge)
    except ValueError:
        return pd.DataFrame()


def _predictions_with_actual_goals(
    preds: pd.DataFrame, matches: pd.DataFrame, season: int
) -> pd.DataFrame:
    """Predictions joined to the goals actually scored, newest match first."""
    season_matches = matches[matches["season"] == season].copy()
    season_matches["date"] = pd.to_datetime(season_matches["date"])
    preds = preds.copy()
    preds["date"] = pd.to_datetime(preds["date"])

    goals = season_matches[["date", "home_team", "away_team", "home_goals", "away_goals"]]
    joined = preds.merge(goals, on=["date", "home_team", "away_team"], how="left")
    return joined.sort_values(["date", "home_team"], ascending=[False, True])


def _optional_int(value) -> int | None:
    return int(value) if pd.notna(value) else None


def _track_record_item(row) -> dict:
    """One predicted match, with the model's most likely outcome and whether it was right."""
    probabilities = {"H": float(row.p_home), "D": float(row.p_draw), "A": float(row.p_away)}
    top_pick = max(probabilities, key=probabilities.__getitem__)
    return {
        "date": str(pd.Timestamp(row.date).date()),
        "home": row.home_team,
        "away": row.away_team,
        "home_goals": _optional_int(row.home_goals),
        "away_goals": _optional_int(row.away_goals),
        "result": row.result,
        "p_home": round(probabilities["H"], 4),
        "p_draw": round(probabilities["D"], 4),
        "p_away": round(probabilities["A"], 4),
        "top_pick": top_pick,
        "hit": top_pick == row.result,
    }


SKILL_SERIES_MAX_POINTS = 30
SKILL_SERIES_FIRST_MATCH = 10


def _skill_series(preds: pd.DataFrame, matches: pd.DataFrame) -> list[dict]:
    """The model's running edge over the baseline, thinned to about 30 chart points."""
    skill = backtest.cumulative_skill(preds, matches)
    n_matches = len(skill)
    first_match = min(SKILL_SERIES_FIRST_MATCH, n_matches)
    step = max(1, n_matches // SKILL_SERIES_MAX_POINTS)

    match_counts = list(range(first_match, n_matches + 1, step))
    if match_counts[-1] != n_matches:
        match_counts.append(n_matches)
    return [{"n": count, "pct": round(float(skill[count - 1]) * 100, 2)} for count in match_counts]


def _build_track_record(
    matches: pd.DataFrame,
    season: int,
    preds: pd.DataFrame | None = None,
    half_life_days: float = 365.0,
    ridge: float = 1.0,
) -> dict:
    """Score match-by-match out-of-sample predictions against actual results for `season`."""
    if preds is None:
        preds = _walk_forward_or_empty(matches, season, half_life_days, ridge)
    if preds.empty:
        return {"summary": {"n": 0, "hits": 0, "accuracy": 0.0}, "matches": [], "skill": []}

    joined = _predictions_with_actual_goals(preds, matches, season)
    items = [_track_record_item(row) for row in joined.itertuples(index=False)]
    hits = sum(item["hit"] for item in items)
    scores = backtest.score(preds)
    return {
        "summary": {
            "n": len(items),
            "hits": hits,
            "accuracy": round(hits / len(items), 4) if items else 0.0,
            "brier": round(scores["brier"], 4),
            "rps": round(scores["rps"], 4),
            "log_loss": round(scores["log_loss"], 4),
        },
        "matches": items,
        "skill": _skill_series(preds, matches),
    }


def _standings_row(sim_row, club: dict, fitted: model.DixonColes) -> dict:
    attack = fitted.attack.get(sim_row.team, fitted.default_attack)
    defence = fitted.defence.get(sim_row.team, fitted.default_defence)
    return {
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


def _build_standings_rows(
    sim_df: pd.DataFrame,
    standings: dict[str, dict],
    fitted: model.DixonColes,
) -> list[dict]:
    """Merge current league standings, model ratings, and Monte Carlo probabilities."""
    return [
        _standings_row(sim_row, standings[sim_row.team], fitted)
        for sim_row in sim_df.itertuples(index=False)
    ]


def _dashboard_meta(
    season: int,
    n_played: int,
    n_fixtures_remaining: int,
    n_sims: int,
    half_life_days: float,
    fitted: model.DixonColes,
    matches: pd.DataFrame,
) -> dict:
    generated_at = dt.datetime.now(dt.timezone.utc)
    return {
        "season": season,
        "season_label": _season_label(season),
        "generated_at": generated_at.strftime("%Y-%m-%d %H:%M UTC"),
        "last_match_date": str(pd.to_datetime(matches["date"]).max().date()),
        "matches_played": n_played,
        "fixtures_remaining": n_fixtures_remaining,
        "n_sims": n_sims,
        "home_adv": round(fitted.home_adv, 3),
        "rho": round(fitted.rho, 3),
        "half_life_days": half_life_days,
    }


def _backtest_sections(
    matches: pd.DataFrame,
    season: int,
    spi: pd.DataFrame | None,
    include_backtest: bool,
    half_life_days: float,
    ridge: float,
) -> tuple[list[dict], dict, dict]:
    """(per-season scores, calibration, track record for `season`)."""
    backtest_rows, calibration, preds_by_season = [], dict(EMPTY_CALIBRATION), {}
    if include_backtest:
        backtest_rows, calibration, preds_by_season = _backtest_summary(
            matches, spi, half_life_days=half_life_days, ridge=ridge
        )
    track_record = _build_track_record(
        matches,
        season,
        preds=preds_by_season.get(season),
        half_life_days=half_life_days,
        ridge=ridge,
    )
    return backtest_rows, calibration, track_record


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
    if len(teams) < MIN_TEAMS_FOR_DASHBOARD:
        raise ValueError(f"only {len(teams)} teams found for season {season}")

    fitted = model.fit(matches, half_life_days=half_life_days, ridge=ridge)
    sim_df = simulate.simulate_season(fitted, played, teams, n_sims=n_sims)
    standings = _current_standings(played, teams)
    fixtures = _remaining_fixtures(
        fitted,
        played,
        teams,
        season=season,
        scheduled_fixtures=storage.load_table_if_exists(con, "fixtures"),
    )

    backtest_rows, calibration, track_record = _backtest_sections(
        matches,
        season,
        spi=storage.load_table_if_exists(con, "spi_pl"),
        include_backtest=include_backtest,
        half_life_days=half_life_days,
        ridge=ridge,
    )

    n_fixtures_remaining = int(sim_df.attrs.get("fixtures_remaining", len(fixtures)))
    return {
        "meta": _dashboard_meta(
            season, len(played), n_fixtures_remaining, n_sims, half_life_days, fitted, matches
        ),
        "standings": _build_standings_rows(sim_df, standings, fitted),
        "fixtures": fixtures,
        "backtest": backtest_rows,
        "calibration": calibration,
        "track_record": track_record,
    }


def render_dashboard(data: dict, out_dir: Path | str = "docs") -> Path:
    """Write the static HTML, CSS, JavaScript modules and data.json into `out_dir`.

    Every stylesheet, script and module link carries `?v=<hash of the site files>`, so a browser
    holding an older copy of any one file fetches the new one instead of mixing old and new.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    version = _site_version()
    shutil.copy2(STATIC_DIR / "styles.css", out / "styles.css")
    shutil.copy2(STATIC_DIR / "_headers", out / "_headers")
    shutil.copy2(STATIC_DIR / "og-image.png", out / "og-image.png")  # link-preview image
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace('href="styles.css"', f'href="styles.css?v={version}"')
    html = html.replace('src="app.js"', f'src="app.js?v={version}"')
    (out / "index.html").write_text(html, encoding="utf-8")
    # The JavaScript modules: replace the folder so a module removed from static/ cannot linger.
    shutil.rmtree(out / "js", ignore_errors=True)
    (out / "js").mkdir()
    for module in [STATIC_DIR / "app.js", *sorted((STATIC_DIR / "js").glob("*.js"))]:
        target = out / module.relative_to(STATIC_DIR)
        source = module.read_text(encoding="utf-8")
        target.write_text(_version_imports(source, version), encoding="utf-8")
    (out / "data.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return out / "index.html"


def _site_version() -> str:
    """Short hash of every file in static/; changes whenever any site file changes."""
    fingerprint = hashlib.sha256()
    for path in sorted(STATIC_DIR.rglob("*")):
        if path.is_file():
            fingerprint.update(path.read_bytes())
    return fingerprint.hexdigest()[:10]


def _version_imports(source: str, version: str) -> str:
    """Add `?v=<version>` to each relative `from "./x.js"` import in a JavaScript module."""
    return re.sub(r'(from\s+["\'])(\.{1,2}/[^"\']+\.js)(["\'])', rf"\1\2?v={version}\3", source)
