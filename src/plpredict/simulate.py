"""Monte Carlo season simulation: title, top-4 and relegation probabilities."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .model import MAX_GOALS, DixonColes


def _seed_played_matches(
    played: pd.DataFrame,
    team_to_idx: dict[str, int],
    points: np.ndarray,
    goals_for: np.ndarray,
    goals_against: np.ndarray,
) -> set[tuple[str, str]]:
    """Apply already-played match results across all simulation runs."""
    played_pairs: set[tuple[str, str]] = set()
    for match in played.itertuples(index=False):
        if match.home_team not in team_to_idx or match.away_team not in team_to_idx:
            continue
        home_idx = team_to_idx[match.home_team]
        away_idx = team_to_idx[match.away_team]
        played_pairs.add((match.home_team, match.away_team))

        if match.home_goals > match.away_goals:
            home_pts, away_pts = 3, 0
        elif match.home_goals < match.away_goals:
            home_pts, away_pts = 0, 3
        else:
            home_pts, away_pts = 1, 1

        points[:, home_idx] += home_pts
        points[:, away_idx] += away_pts
        goals_for[:, home_idx] += match.home_goals
        goals_against[:, home_idx] += match.away_goals
        goals_for[:, away_idx] += match.away_goals
        goals_against[:, away_idx] += match.home_goals
    return played_pairs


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
    team_to_idx = {team: idx for idx, team in enumerate(teams)}
    n_teams = len(teams)

    points = np.zeros((n_sims, n_teams))
    goals_for = np.zeros((n_sims, n_teams))
    goals_against = np.zeros((n_sims, n_teams))

    played_pairs = _seed_played_matches(played, team_to_idx, points, goals_for, goals_against)

    grid_size = MAX_GOALS + 1
    n_remaining = 0
    for home in teams:
        for away in teams:
            if home == away or (home, away) in played_pairs:
                continue
            n_remaining += 1
            cdf = np.cumsum(model.score_matrix(home, away).ravel())
            sampled_cells = np.minimum(np.searchsorted(cdf, rng.random(n_sims)), grid_size**2 - 1)
            sim_home_goals = sampled_cells // grid_size
            sim_away_goals = sampled_cells % grid_size

            home_idx, away_idx = team_to_idx[home], team_to_idx[away]
            points[:, home_idx] += np.where(
                sim_home_goals > sim_away_goals, 3, np.where(sim_home_goals == sim_away_goals, 1, 0)
            )
            points[:, away_idx] += np.where(
                sim_away_goals > sim_home_goals, 3, np.where(sim_home_goals == sim_away_goals, 1, 0)
            )
            goals_for[:, home_idx] += sim_home_goals
            goals_against[:, home_idx] += sim_away_goals
            goals_for[:, away_idx] += sim_away_goals
            goals_against[:, away_idx] += sim_home_goals

    # Table order: points, goal difference, goals for; random noise (<1) breaks exact ties.
    sort_key = (
        points * 1e6
        + (goals_for - goals_against + 500) * 1e3
        + goals_for
        + rng.random((n_sims, n_teams)) * 0.5
    )
    position = (-sort_key).argsort(axis=1).argsort(axis=1) + 1

    table = pd.DataFrame(
        {
            "team": teams,
            "exp_points": points.mean(axis=0).round(1),
            "exp_position": position.mean(axis=0).round(2),
            "p_title": (position == 1).mean(axis=0),
            "p_top4": (position <= 4).mean(axis=0),
            "p_relegation": (position > n_teams - 3).mean(axis=0),
        }
    )
    table.attrs["fixtures_remaining"] = n_remaining
    return table.sort_values("exp_points", ascending=False).reset_index(drop=True)
