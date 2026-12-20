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
    df = matches.copy()
    df["date"] = pd.to_datetime(df["date"])
    if as_of is not None:
        df = df[df["date"] < pd.Timestamp(as_of)]
    if len(df) < 50:
        raise ValueError(f"need at least 50 matches to fit, got {len(df)}")

    ref_date = pd.Timestamp(as_of) if as_of is not None else df["date"].max() + pd.Timedelta(days=1)
    age_days = (ref_date - df["date"]).dt.days.clip(lower=0).to_numpy(dtype=float)
    weights = 0.5 ** (age_days / half_life_days)

    teams = sorted(set(df["home_team"]) | set(df["away_team"]))
    team_to_idx = {team: idx for idx, team in enumerate(teams)}
    n_teams = len(teams)

    home_idx = df["home_team"].map(team_to_idx).to_numpy()
    away_idx = df["away_team"].map(team_to_idx).to_numpy()
    home_goals = df["home_goals"].to_numpy(dtype=float)
    away_goals = df["away_goals"].to_numpy(dtype=float)
    log_factorials = gammaln(home_goals + 1) + gammaln(away_goals + 1)

    is_0_0 = (home_goals == 0) & (away_goals == 0)
    is_0_1 = (home_goals == 0) & (away_goals == 1)
    is_1_0 = (home_goals == 1) & (away_goals == 0)
    is_1_1 = (home_goals == 1) & (away_goals == 1)

    def unpack_params(params: np.ndarray) -> tuple[np.ndarray, np.ndarray, float, float]:
        # Centre attack/defence around 0 because only rating differences are identifiable.
        attack = params[:n_teams] - params[:n_teams].mean()
        defence = params[n_teams : 2 * n_teams] - params[n_teams : 2 * n_teams].mean()
        home_adv = params[2 * n_teams]
        rho = params[2 * n_teams + 1]
        return attack, defence, home_adv, rho

    def neg_log_likelihood(params: np.ndarray) -> float:
        attack, defence, home_adv, rho = unpack_params(params)
        eta_home = attack[home_idx] - defence[away_idx] + home_adv
        eta_away = attack[away_idx] - defence[home_idx]
        home_xg, away_xg = np.exp(eta_home), np.exp(eta_away)

        log_lik = (
            home_goals * eta_home
            - home_xg
            + away_goals * eta_away
            - away_xg
            - log_factorials
        )
        tau = np.ones_like(home_xg)
        tau[is_0_0] = 1 - home_xg[is_0_0] * away_xg[is_0_0] * rho
        tau[is_0_1] = 1 + home_xg[is_0_1] * rho
        tau[is_1_0] = 1 + away_xg[is_1_0] * rho
        tau[is_1_1] = 1 - rho
        log_lik += np.log(np.clip(tau, 1e-10, None))

        penalty = ridge * (
            np.sum((attack - prior_attack) ** 2) + np.sum((defence - prior_defence) ** 2)
        )
        return float(-(weights * log_lik).sum() + penalty)

    prior_attack = np.zeros(n_teams)
    prior_defence = np.zeros(n_teams)
    if promoted_prior is not None:
        for team in set(promoted) & team_to_idx.keys():
            prior_attack[team_to_idx[team]] = promoted_prior[0]
            prior_defence[team_to_idx[team]] = promoted_prior[1]

    initial_params = np.zeros(2 * n_teams + 2)
    initial_params[2 * n_teams] = 0.25
    bounds = [(None, None)] * (2 * n_teams + 1) + [(-0.3, 0.3)]

    result = minimize(neg_log_likelihood, initial_params, method="L-BFGS-B", bounds=bounds)
    if not result.success and not np.isfinite(result.fun):
        raise RuntimeError(f"model fit failed: {result.message}")

    attack, defence, home_adv, rho = unpack_params(result.x)
    return DixonColes(
        attack={team: float(attack[idx]) for team, idx in team_to_idx.items()},
        defence={team: float(defence[idx]) for team, idx in team_to_idx.items()},
        home_adv=float(home_adv),
        rho=float(rho),
        half_life_days=half_life_days,
        n_matches=len(df),
        # A club with no games yet. With a promoted prior it starts at that prior; otherwise at
        # the 25th percentile of ratings, since promoted sides are usually among the weakest.
        default_attack=(
            float(promoted_prior[0]) if promoted_prior else float(np.percentile(attack, 25))
        ),
        default_defence=(
            float(promoted_prior[1]) if promoted_prior else float(np.percentile(defence, 25))
        ),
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
    df = matches.copy()
    df["date"] = pd.to_datetime(df["date"])
    history: dict[int, list[tuple[float, float]]] = {}
    for season in sorted(df["season"].unique()):
        promoted = promoted_clubs(df, int(season))
        if not promoted:
            continue
        upto = df[df["season"] <= season]
        end = upto["date"].max() + pd.Timedelta(days=1)
        fitted = fit(upto, as_of=end, half_life_days=half_life_days, ridge=ridge)
        history[int(season)] = [
            (fitted.attack[team], fitted.defence[team]) for team in promoted if team in fitted.attack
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
    observed = [pair for s, pairs in history.items() if s < season for pair in pairs]
    if len(observed) < min_clubs:
        return None
    arr = np.asarray(observed, dtype=float)
    return float(arr[:, 0].mean()), float(arr[:, 1].mean())
