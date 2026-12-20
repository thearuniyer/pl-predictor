"""Dixon-Coles match model with exponential time decay.

Each team has an attack and a defence strength (higher = better for both). Expected goals:

    home = exp(attack[home] - defence[away] + home_adv)
    away = exp(attack[away] - defence[home])

Goals are Poisson, with the Dixon-Coles correction (rho) for the low scores 0-0, 1-0, 0-1, 1-1.
Older matches are down-weighted with a half-life, so ratings track current form.

Reference: Dixon & Coles (1997), "Modelling association football scores and inefficiencies in
the football betting market".
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import gammaln
from scipy.stats import poisson

MAX_GOALS = 10


@dataclass
class DixonColes:
    attack: dict[str, float]
    defence: dict[str, float]
    home_adv: float
    rho: float
    half_life_days: float
    n_matches: int
    default_attack: float
    default_defence: float

    @property
    def teams(self) -> list[str]:
        return sorted(self.attack)

    def expected_goals(self, home: str, away: str) -> tuple[float, float]:
        """Unknown teams (e.g. newly promoted) get weak default ratings."""
        home_att = self.attack.get(home, self.default_attack)
        home_def = self.defence.get(home, self.default_defence)
        away_att = self.attack.get(away, self.default_attack)
        away_def = self.defence.get(away, self.default_defence)
        return (
            float(np.exp(home_att - away_def + self.home_adv)),
            float(np.exp(away_att - home_def)),
        )

    def score_matrix(self, home: str, away: str, max_goals: int = MAX_GOALS) -> np.ndarray:
        """P(home scores i, away scores j) as a (max_goals+1)^2 matrix summing to 1."""
        home_xg, away_xg = self.expected_goals(home, away)
        goals = np.arange(max_goals + 1)
        matrix = np.outer(poisson.pmf(goals, home_xg), poisson.pmf(goals, away_xg))
        matrix[0, 0] *= 1 - home_xg * away_xg * self.rho
        matrix[0, 1] *= 1 + home_xg * self.rho
        matrix[1, 0] *= 1 + away_xg * self.rho
        matrix[1, 1] *= 1 - self.rho
        return matrix / matrix.sum()

    def outcome_probs(self, home: str, away: str) -> tuple[float, float, float]:
        """(P(home win), P(draw), P(away win))."""
        return outcome_from_matrix(self.score_matrix(home, away))


def outcome_from_matrix(score_matrix: np.ndarray) -> tuple[float, float, float]:
    """Sum lower triangle (home win), diagonal (draw), and upper triangle (away win)."""
    return (
        float(np.tril(score_matrix, -1).sum()),
        float(np.trace(score_matrix)),
        float(np.triu(score_matrix, 1).sum()),
    )


MIN_MATCHES_TO_FIT = 50
LOW_SCORE_PROBABILITY_FLOOR = 1e-10
INITIAL_HOME_ADVANTAGE = 0.25
RHO_BOUNDS = (-0.3, 0.3)
DEFAULT_RATING_PERCENTILE = 25


@dataclass
class _TrainingData:
    """Everything the likelihood needs, prepared once so each evaluation is just arithmetic."""

    n_teams: int
    home_idx: np.ndarray
    away_idx: np.ndarray
    home_goals: np.ndarray
    away_goals: np.ndarray
    log_factorials: np.ndarray
    weights: np.ndarray
    is_0_0: np.ndarray
    is_0_1: np.ndarray
    is_1_0: np.ndarray
    is_1_1: np.ndarray
    prior_attack: np.ndarray
    prior_defence: np.ndarray
    ridge: float


def _select_training_matches(
    matches: pd.DataFrame, as_of: pd.Timestamp | str | None
) -> pd.DataFrame:
    training = matches.copy()
    training["date"] = pd.to_datetime(training["date"])
    if as_of is not None:
        training = training[training["date"] < pd.Timestamp(as_of)]
    if len(training) < MIN_MATCHES_TO_FIT:
        raise ValueError(f"need at least {MIN_MATCHES_TO_FIT} matches to fit, got {len(training)}")
    return training


def _time_decay_weights(
    training: pd.DataFrame, as_of: pd.Timestamp | str | None, half_life_days: float
) -> np.ndarray:
    """Weight 1 for a match today, 0.5 after one half-life, 0.25 after two, and so on."""
    if as_of is None:
        reference_date = training["date"].max() + pd.Timedelta(days=1)
    else:
        reference_date = pd.Timestamp(as_of)
    age_in_days = (reference_date - training["date"]).dt.days.clip(lower=0).to_numpy(dtype=float)
    return 0.5 ** (age_in_days / half_life_days)


def _prior_ratings(
    team_to_idx: dict[str, int],
    promoted: Iterable[str],
    promoted_prior: tuple[float, float] | None,
) -> tuple[np.ndarray, np.ndarray]:
    """The rating each club is pulled toward: 0 (league average), or the promoted prior."""
    prior_attack = np.zeros(len(team_to_idx))
    prior_defence = np.zeros(len(team_to_idx))
    if promoted_prior is None:
        return prior_attack, prior_defence

    for team in set(promoted) & team_to_idx.keys():
        prior_attack[team_to_idx[team]] = promoted_prior[0]
        prior_defence[team_to_idx[team]] = promoted_prior[1]
    return prior_attack, prior_defence


def _build_training_data(
    training: pd.DataFrame,
    weights: np.ndarray,
    team_to_idx: dict[str, int],
    ridge: float,
    promoted: Iterable[str],
    promoted_prior: tuple[float, float] | None,
) -> _TrainingData:
    home_goals = training["home_goals"].to_numpy(dtype=float)
    away_goals = training["away_goals"].to_numpy(dtype=float)
    prior_attack, prior_defence = _prior_ratings(team_to_idx, promoted, promoted_prior)
    return _TrainingData(
        n_teams=len(team_to_idx),
        home_idx=training["home_team"].map(team_to_idx).to_numpy(),
        away_idx=training["away_team"].map(team_to_idx).to_numpy(),
        home_goals=home_goals,
        away_goals=away_goals,
        log_factorials=gammaln(home_goals + 1) + gammaln(away_goals + 1),
        weights=weights,
        is_0_0=(home_goals == 0) & (away_goals == 0),
        is_0_1=(home_goals == 0) & (away_goals == 1),
        is_1_0=(home_goals == 1) & (away_goals == 0),
        is_1_1=(home_goals == 1) & (away_goals == 1),
        prior_attack=prior_attack,
        prior_defence=prior_defence,
        ridge=ridge,
    )


def _unpack_params(params: np.ndarray, n_teams: int) -> tuple[np.ndarray, np.ndarray, float, float]:
    """Split the optimiser's flat vector into attack, defence, home advantage and rho."""
    raw_attack = params[:n_teams]
    raw_defence = params[n_teams : 2 * n_teams]
    # Centre around 0 because only rating differences are identifiable.
    attack = raw_attack - raw_attack.mean()
    defence = raw_defence - raw_defence.mean()
    home_adv = params[2 * n_teams]
    rho = params[2 * n_teams + 1]
    return attack, defence, home_adv, rho


def _low_score_correction(
    data: _TrainingData, home_xg: np.ndarray, away_xg: np.ndarray, rho: float
) -> np.ndarray:
    """Dixon-Coles tau: nudges the probability of 0-0, 0-1, 1-0 and 1-1 away from independence."""
    tau = np.ones_like(home_xg)
    tau[data.is_0_0] = 1 - home_xg[data.is_0_0] * away_xg[data.is_0_0] * rho
    tau[data.is_0_1] = 1 + home_xg[data.is_0_1] * rho
    tau[data.is_1_0] = 1 + away_xg[data.is_1_0] * rho
    tau[data.is_1_1] = 1 - rho
    return tau


def _ridge_penalty(data: _TrainingData, attack: np.ndarray, defence: np.ndarray) -> float:
    attack_distance = np.sum((attack - data.prior_attack) ** 2)
    defence_distance = np.sum((defence - data.prior_defence) ** 2)
    return data.ridge * (attack_distance + defence_distance)


def _negative_log_likelihood(params: np.ndarray, data: _TrainingData) -> float:
    attack, defence, home_adv, rho = _unpack_params(params, data.n_teams)
    log_home_xg = attack[data.home_idx] - defence[data.away_idx] + home_adv
    log_away_xg = attack[data.away_idx] - defence[data.home_idx]
    home_xg, away_xg = np.exp(log_home_xg), np.exp(log_away_xg)

    poisson_log_likelihood = (
        data.home_goals * log_home_xg
        - home_xg
        + data.away_goals * log_away_xg
        - away_xg
        - data.log_factorials
    )
    tau = _low_score_correction(data, home_xg, away_xg, rho)
    log_likelihood = poisson_log_likelihood + np.log(
        np.clip(tau, LOW_SCORE_PROBABILITY_FLOOR, None)
    )

    penalty = _ridge_penalty(data, attack, defence)
    return float(-(data.weights * log_likelihood).sum() + penalty)


def _optimise_parameters(data: _TrainingData) -> np.ndarray:
    initial_params = np.zeros(2 * data.n_teams + 2)
    initial_params[2 * data.n_teams] = INITIAL_HOME_ADVANTAGE
    unbounded_ratings_and_home_adv = [(None, None)] * (2 * data.n_teams + 1)
    bounds = unbounded_ratings_and_home_adv + [RHO_BOUNDS]

    result = minimize(
        _negative_log_likelihood, initial_params, args=(data,), method="L-BFGS-B", bounds=bounds
    )
    if not result.success and not np.isfinite(result.fun):
        raise RuntimeError(f"model fit failed: {result.message}")
    return result.x


def _default_rating(prior_value: float | None, fitted_ratings: np.ndarray) -> float:
    """Rating for a club with no games: the promoted prior if there is one, else a weak default."""
    if prior_value is not None:
        return float(prior_value)
    return float(np.percentile(fitted_ratings, DEFAULT_RATING_PERCENTILE))


def fit(
    matches: pd.DataFrame,
    as_of: pd.Timestamp | str | None = None,
    half_life_days: float = 365.0,
    ridge: float = 1.0,
    promoted: Iterable[str] = (),
    promoted_prior: tuple[float, float] | None = None,
) -> DixonColes:
    """Fit on matches played strictly before `as_of` (default: use everything).

    `promoted` + `promoted_prior` switch on the promoted-club prior. The ridge penalty normally
    pulls every club toward the league average (rating 0). For the clubs in `promoted` it pulls
    toward `promoted_prior` = (attack, defence) instead, the typical first-season rating of a
    promoted club, and a club with no games yet starts exactly there. Without a prior the old
    rule applies: unseen clubs get the 25th-percentile rating and the ridge pulls toward 0.
    """
    training = _select_training_matches(matches, as_of)
    weights = _time_decay_weights(training, as_of, half_life_days)
    teams = sorted(set(training["home_team"]) | set(training["away_team"]))
    team_to_idx = {team: idx for idx, team in enumerate(teams)}

    data = _build_training_data(training, weights, team_to_idx, ridge, promoted, promoted_prior)
    best_params = _optimise_parameters(data)
    attack, defence, home_adv, rho = _unpack_params(best_params, data.n_teams)

    prior_attack = None if promoted_prior is None else promoted_prior[0]
    prior_defence = None if promoted_prior is None else promoted_prior[1]
    return DixonColes(
        attack={team: float(attack[idx]) for team, idx in team_to_idx.items()},
        defence={team: float(defence[idx]) for team, idx in team_to_idx.items()},
        home_adv=float(home_adv),
        rho=float(rho),
        half_life_days=half_life_days,
        n_matches=len(training),
        default_attack=_default_rating(prior_attack, attack),
        default_defence=_default_rating(prior_defence, defence),
    )


def promoted_clubs(matches: pd.DataFrame, season: int, extra_teams: Iterable[str] = ()) -> set[str]:
    """Clubs in `season` that were not in the league the season before.

    Pass the fixture list as `extra_teams` before a season starts, when nobody has played yet.
    Returns an empty set if the previous season is not in the data, because then "promoted"
    cannot be told apart from "first season we happen to have".
    """
    current = matches[matches["season"] == season]
    previous = matches[matches["season"] == season - 1]
    if previous.empty:
        return set()
    this_season = set(current["home_team"]) | set(current["away_team"]) | set(extra_teams)
    last_season = set(previous["home_team"]) | set(previous["away_team"])
    return this_season - last_season


def first_season_ratings(
    matches: pd.DataFrame, half_life_days: float = 365.0, ridge: float = 1.0
) -> dict[int, list[tuple[float, float]]]:
    """For each season, the end-of-season (attack, defence) of the clubs promoted into it.

    Each rating comes from a plain fit on everything up to the end of that season, so the value
    for season `s` only uses matches played by the end of `s`. `promoted_prior_for` then averages
    seasons strictly before the one being predicted. Ratings are shrunk toward 0 by the ridge,
    so these averages are, if anything, slightly too close to the league average.
    """
    all_matches = matches.copy()
    all_matches["date"] = pd.to_datetime(all_matches["date"])
    history: dict[int, list[tuple[float, float]]] = {}
    for season in sorted(all_matches["season"].unique()):
        promoted = promoted_clubs(all_matches, int(season))
        if not promoted:
            continue

        matches_through_season = all_matches[all_matches["season"] <= season]
        day_after_season_ends = matches_through_season["date"].max() + pd.Timedelta(days=1)
        fitted = fit(
            matches_through_season,
            as_of=day_after_season_ends,
            half_life_days=half_life_days,
            ridge=ridge,
        )
        # Sorted so the ratings are averaged in the same order on every run (set order varies).
        history[int(season)] = [
            (fitted.attack[team], fitted.defence[team])
            for team in sorted(promoted)
            if team in fitted.attack
        ]
    return history


def promoted_prior_for(
    season: int,
    history: dict[int, list[tuple[float, float]]],
    min_clubs: int = 6,
) -> tuple[float, float] | None:
    """Average first-season rating of clubs promoted before `season`, or None if too few seen.

    Returns None rather than a noisy guess: with fewer than `min_clubs` past promoted clubs
    (about two seasons) the caller falls back to the old 25th-percentile rule.
    """
    earlier_ratings = [
        rating
        for history_season, season_ratings in history.items()
        if history_season < season
        for rating in season_ratings
    ]
    if len(earlier_ratings) < min_clubs:
        return None

    ratings = np.asarray(earlier_ratings, dtype=float)
    return float(ratings[:, 0].mean()), float(ratings[:, 1].mean())
