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
    stats = {
        t: {"mp": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0, "gd": 0, "pts": 0}
        for t in teams
    }
    for r in played.itertuples(index=False):
        if r.home_team not in stats or r.away_team not in stats:
            continue
        hs, as_ = stats[r.home_team], stats[r.away_team]
        hg, ag = int(r.home_goals), int(r.away_goals)
        hs["mp"] += 1
        as_["mp"] += 1
        hs["gf"] += hg
        hs["ga"] += ag
        as_["gf"] += ag
        as_["ga"] += hg
        if hg > ag:
            hs["w"] += 1
            hs["pts"] += 3
            as_["l"] += 1
        elif hg < ag:
            as_["w"] += 1
            as_["pts"] += 3
            hs["l"] += 1
        else:
            hs["d"] += 1
            as_["d"] += 1
            hs["pts"] += 1
            as_["pts"] += 1
    for s in stats.values():
        s["gd"] = s["gf"] - s["ga"]
    return stats


def _remaining_fixtures(
    fitted: model.DixonColes,
    played: pd.DataFrame,
    teams: list[str],
) -> list[dict]:
    played_pairs = {(r.home_team, r.away_team) for r in played.itertuples(index=False)}
    fixtures = []
    for home in teams:
        for away in teams:
            if home == away or (home, away) in played_pairs:
                continue
            lam, mu = fitted.expected_goals(home, away)
            ph, pd_, pa = fitted.outcome_probs(home, away)
            fixtures.append(
                {
                    "home": home,
                    "away": away,
                    "xg_home": round(lam, 2),
                    "xg_away": round(mu, 2),
                    "p_home": round(ph, 4),
                    "p_draw": round(pd_, 4),
                    "p_away": round(pa, 4),
                }
            )
    return fixtures


def _backtest_summary(
    matches: pd.DataFrame,
    spi: pd.DataFrame | None,
    refit_days: int = 28,
    half_life_days: float = 365.0,
    ridge: float = 1e-3,
) -> list[dict]:
    seasons = sorted(int(s) for s in matches["season"].unique())
    if len(seasons) < 2:
        return []
    rows = []
    for s in seasons[1:]:
        preds = backtest.walk_forward(
            matches,
            s,
            refit_days=refit_days,
            half_life_days=half_life_days,
            ridge=ridge,
        )
        if preds.empty:
            continue
        used_spi = spi
        if used_spi is not None and not used_spi.empty:
            try:
                table = backtest.compare(preds, matches, used_spi)
            except ValueError:
                table = backtest.compare(preds, matches, None)
        else:
            table = backtest.compare(preds, matches, None)

        entry: dict = {
            "season": s,
            "label": f"{s}/{(s + 1) % 100:02d}",
            "n": int(table.loc["plpredict model", "n"]),
            "models": {},
        }
        for name in table.index:
            entry["models"][name] = {
                "brier": round(float(table.loc[name, "brier"]), 4),
                "rps": round(float(table.loc[name, "rps"]), 4),
                "log_loss": round(float(table.loc[name, "log_loss"]), 4),
            }
        rows.append(entry)
    return rows


def build_dashboard_data(
    con: duckdb.DuckDBPyConnection,
    season: int,
    n_sims: int = 10_000,
    half_life_days: float = 365.0,
    ridge: float = 1e-3,
    include_backtest: bool = True,
) -> dict:
    """Compute forecast table, remaining fixtures, ratings, and backtest metrics."""
    matches = storage.load_matches(con)
    played = matches[matches["season"] == season]
    teams = sorted(set(played["home_team"]) | set(played["away_team"]))
    if len(teams) < 4:
        raise ValueError(f"only {len(teams)} teams found for season {season}")

    fitted = model.fit(matches, half_life_days=half_life_days, ridge=ridge)
    sim_df = simulate.simulate_season(fitted, played, teams, n_sims=n_sims)
    standings = _current_standings(played, teams)

    table_rows = []
    for r in sim_df.itertuples(index=False):
        st = standings[r.team]
        att = fitted.attack.get(r.team, fitted.default_attack)
        dfn = fitted.defence.get(r.team, fitted.default_defence)
        table_rows.append(
            {
                "team": r.team,
                "mp": st["mp"],
                "w": st["w"],
                "d": st["d"],
                "l": st["l"],
                "gf": st["gf"],
                "ga": st["ga"],
                "gd": st["gd"],
                "pts": st["pts"],
                "attack": round(att, 3),
                "defence": round(dfn, 3),
                "rating": round(att + dfn, 3),
                "exp_points": float(r.exp_points),
                "exp_position": float(r.exp_position),
                "p_title": round(float(r.p_title), 4),
                "p_top4": round(float(r.p_top4), 4),
                "p_relegation": round(float(r.p_relegation), 4),
            }
        )

    fixtures = _remaining_fixtures(fitted, played, teams)
    spi = storage.load_table_if_exists(con, "spi_pl")
    bt_rows = (
        _backtest_summary(matches, spi, half_life_days=half_life_days, ridge=ridge)
        if include_backtest
        else []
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
    }


def render_dashboard(data: dict, out_dir: Path | str = "docs") -> Path:
    """Write static HTML/CSS/JS and data.json into `out_dir`."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for asset in ("index.html", "styles.css", "app.js"):
        shutil.copy2(STATIC_DIR / asset, out / asset)
    (out / "data.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return out / "index.html"
