"""Monte Carlo season simulation: title, top-4 and relegation probabilities."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .model import MAX_GOALS, DixonColes


def simulate_season(
    model: DixonColes,
    played: pd.DataFrame,
    teams: list[str],
    n_sims: int = 10_000,
    seed: int = 0,
) -> pd.DataFrame:
    """Simulate the rest of a double round-robin season.

    `played` holds this season's finished matches. Every ordered (home, away) pairing among
    `teams` that has not been played yet is simulated `n_sims` times from the model.
    """
    if len(teams) < 4:
        raise ValueError("need at least 4 teams")
    rng = np.random.default_rng(seed)
    t_index = {t: i for i, t in enumerate(teams)}
    n_teams = len(teams)

    pts = np.zeros((n_sims, n_teams))
    gf = np.zeros((n_sims, n_teams))
    ga = np.zeros((n_sims, n_teams))

    played_pairs = set()
    for r in played.itertuples(index=False):
        if r.home_team not in t_index or r.away_team not in t_index:
            continue
        hi, ai = t_index[r.home_team], t_index[r.away_team]
        played_pairs.add((r.home_team, r.away_team))
        hp, ap = (3, 0) if r.home_goals > r.away_goals else (0, 3) if r.home_goals < r.away_goals else (1, 1)
        pts[:, hi] += hp
        pts[:, ai] += ap
        gf[:, hi] += r.home_goals
        ga[:, hi] += r.away_goals
        gf[:, ai] += r.away_goals
        ga[:, ai] += r.home_goals

    k = MAX_GOALS + 1
    n_remaining = 0
    for home in teams:
        for away in teams:
            if home == away or (home, away) in played_pairs:
                continue
            n_remaining += 1
            cum = np.cumsum(model.score_matrix(home, away).ravel())
            draws = np.minimum(np.searchsorted(cum, rng.random(n_sims)), k * k - 1)
            hg, ag = draws // k, draws % k
            hi, ai = t_index[home], t_index[away]
            pts[:, hi] += np.where(hg > ag, 3, np.where(hg == ag, 1, 0))
            pts[:, ai] += np.where(ag > hg, 3, np.where(hg == ag, 1, 0))
            gf[:, hi] += hg
            ga[:, hi] += ag
            gf[:, ai] += ag
            ga[:, ai] += hg

    # Table order: points, goal difference, goals for; random noise (<1) breaks exact ties.
    key = pts * 1e6 + (gf - ga + 500) * 1e3 + gf + rng.random((n_sims, n_teams)) * 0.5
    position = (-key).argsort(axis=1).argsort(axis=1) + 1

    out = pd.DataFrame(
        {
            "team": teams,
            "exp_points": pts.mean(axis=0).round(1),
            "exp_position": position.mean(axis=0).round(2),
            "p_title": (position == 1).mean(axis=0),
            "p_top4": (position <= 4).mean(axis=0),
            "p_relegation": (position > n_teams - 3).mean(axis=0),
        }
    )
    out.attrs["fixtures_remaining"] = n_remaining
    return out.sort_values("exp_points", ascending=False).reset_index(drop=True)
