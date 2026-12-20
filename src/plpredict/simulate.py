"""Monte Carlo season simulation: title, top-4 and relegation probabilities."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .model import MAX_GOALS, DixonColes

MIN_TEAMS = 4
TOP_FOUR = 4
RELEGATION_PLACES = 3
SCOREBOARD_SIZE = MAX_GOALS + 1


@dataclass
class _SeasonTotals:
    """Points and goals per simulated season (rows) and team (columns)."""

    points: np.ndarray
    goals_for: np.ndarray
    goals_against: np.ndarray

    @classmethod
    def empty(cls, n_sims: int, n_teams: int) -> _SeasonTotals:
        return cls(
            points=np.zeros((n_sims, n_teams)),
            goals_for=np.zeros((n_sims, n_teams)),
            goals_against=np.zeros((n_sims, n_teams)),
        )

    def add_match(self, home_idx: int, away_idx: int, home_goals, away_goals) -> None:
        """Record one match. Goals are a single score (played) or one score per simulation."""
        is_draw = home_goals == away_goals
        self.points[:, home_idx] += np.where(home_goals > away_goals, 3, np.where(is_draw, 1, 0))
        self.points[:, away_idx] += np.where(away_goals > home_goals, 3, np.where(is_draw, 1, 0))
        self.goals_for[:, home_idx] += home_goals
        self.goals_against[:, home_idx] += away_goals
        self.goals_for[:, away_idx] += away_goals
        self.goals_against[:, away_idx] += home_goals


def _add_played_matches(
    played: pd.DataFrame, team_to_idx: dict[str, int], totals: _SeasonTotals
) -> set[tuple[str, str]]:
    """Apply already-played results to every simulation. Returns the pairings that are done."""
    played_pairs: set[tuple[str, str]] = set()
    for match in played.itertuples(index=False):
        both_teams_are_in_table = match.home_team in team_to_idx and match.away_team in team_to_idx
        if not both_teams_are_in_table:
            continue

        played_pairs.add((match.home_team, match.away_team))
        totals.add_match(
            team_to_idx[match.home_team],
            team_to_idx[match.away_team],
            match.home_goals,
            match.away_goals,
        )
    return played_pairs


def _sample_scores(
    model: DixonColes, home: str, away: str, n_sims: int, rng: np.random.Generator
) -> tuple[np.ndarray, np.ndarray]:
    """Draw one (home goals, away goals) result per simulation from the model's score matrix."""
    cumulative = np.cumsum(model.score_matrix(home, away).ravel())
    last_cell = SCOREBOARD_SIZE**2 - 1
    sampled_cells = np.minimum(np.searchsorted(cumulative, rng.random(n_sims)), last_cell)
    return sampled_cells // SCOREBOARD_SIZE, sampled_cells % SCOREBOARD_SIZE


def _simulate_remaining_matches(
    model: DixonColes,
    teams: list[str],
    played_pairs: set[tuple[str, str]],
    totals: _SeasonTotals,
    n_sims: int,
    rng: np.random.Generator,
) -> int:
    """Simulate every home/away pairing not yet played. Returns how many pairings that was."""
    team_to_idx = {team: idx for idx, team in enumerate(teams)}
    n_remaining = 0
    for home in teams:
        for away in teams:
            is_unplayed = home != away and (home, away) not in played_pairs
            if not is_unplayed:
                continue

            n_remaining += 1
            home_goals, away_goals = _sample_scores(model, home, away, n_sims, rng)
            totals.add_match(team_to_idx[home], team_to_idx[away], home_goals, away_goals)
    return n_remaining


def _final_positions(totals: _SeasonTotals, rng: np.random.Generator) -> np.ndarray:
    """League position (1 = champion) of each team in each simulated season."""
    n_sims, n_teams = totals.points.shape
    # Table order: points, goal difference, goals for. Random noise (< 1) breaks exact ties.
    sort_key = (
        totals.points * 1e6
        + (totals.goals_for - totals.goals_against + 500) * 1e3
        + totals.goals_for
        + rng.random((n_sims, n_teams)) * 0.5
    )
    return (-sort_key).argsort(axis=1).argsort(axis=1) + 1


def _forecast_table(
    teams: list[str], totals: _SeasonTotals, position: np.ndarray, n_remaining: int
) -> pd.DataFrame:
    n_teams = len(teams)
    table = pd.DataFrame(
        {
            "team": teams,
            "exp_points": totals.points.mean(axis=0).round(1),
            "exp_position": position.mean(axis=0).round(2),
            "p_title": (position == 1).mean(axis=0),
            "p_top4": (position <= TOP_FOUR).mean(axis=0),
            "p_relegation": (position > n_teams - RELEGATION_PLACES).mean(axis=0),
        }
    )
    table.attrs["fixtures_remaining"] = n_remaining
    return table.sort_values("exp_points", ascending=False).reset_index(drop=True)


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
    if len(teams) < MIN_TEAMS:
        raise ValueError(f"need at least {MIN_TEAMS} teams")

    rng = np.random.default_rng(seed)
    team_to_idx = {team: idx for idx, team in enumerate(teams)}
    totals = _SeasonTotals.empty(n_sims, len(teams))

    played_pairs = _add_played_matches(played, team_to_idx, totals)
    n_remaining = _simulate_remaining_matches(model, teams, played_pairs, totals, n_sims, rng)
    position = _final_positions(totals, rng)
    return _forecast_table(teams, totals, position, n_remaining)
