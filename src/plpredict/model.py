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
        att_h = self.attack.get(home, self.default_attack)
        def_h = self.defence.get(home, self.default_defence)
        att_a = self.attack.get(away, self.default_attack)
        def_a = self.defence.get(away, self.default_defence)
        return (
            float(np.exp(att_h - def_a + self.home_adv)),
            float(np.exp(att_a - def_h)),
        )

    def score_matrix(self, home: str, away: str, max_goals: int = MAX_GOALS) -> np.ndarray:
        """P(home scores i, away scores j) as a (max_goals+1)^2 matrix summing to 1."""
        lam, mu = self.expected_goals(home, away)
        goals = np.arange(max_goals + 1)
        m = np.outer(poisson.pmf(goals, lam), poisson.pmf(goals, mu))
        m[0, 0] *= 1 - lam * mu * self.rho
        m[0, 1] *= 1 + lam * self.rho
        m[1, 0] *= 1 + mu * self.rho
        m[1, 1] *= 1 - self.rho
        return m / m.sum()

    def outcome_probs(self, home: str, away: str) -> tuple[float, float, float]:
        """(P(home win), P(draw), P(away win))."""
        return outcome_from_matrix(self.score_matrix(home, away))


def outcome_from_matrix(m: np.ndarray) -> tuple[float, float, float]:
    return float(np.tril(m, -1).sum()), float(np.trace(m)), float(np.triu(m, 1).sum())


def fit(
    matches: pd.DataFrame,
    as_of: pd.Timestamp | str | None = None,
    half_life_days: float = 365.0,
    ridge: float = 1e-3,
) -> DixonColes:
    """Fit on matches played strictly before `as_of` (default: use everything)."""
    df = matches.copy()
    df["date"] = pd.to_datetime(df["date"])
    if as_of is not None:
        df = df[df["date"] < pd.Timestamp(as_of)]
    if len(df) < 50:
        raise ValueError(f"need at least 50 matches to fit, got {len(df)}")

    ref = pd.Timestamp(as_of) if as_of is not None else df["date"].max() + pd.Timedelta(days=1)
    age_days = (ref - df["date"]).dt.days.clip(lower=0).to_numpy(dtype=float)
    weights = 0.5 ** (age_days / half_life_days)

    teams = sorted(set(df["home_team"]) | set(df["away_team"]))
    index = {t: i for i, t in enumerate(teams)}
    n = len(teams)
    h = df["home_team"].map(index).to_numpy()
    a = df["away_team"].map(index).to_numpy()
    x = df["home_goals"].to_numpy(dtype=float)
    y = df["away_goals"].to_numpy(dtype=float)
    log_fact = gammaln(x + 1) + gammaln(y + 1)
    m00, m01, m10, m11 = (x == 0) & (y == 0), (x == 0) & (y == 1), (x == 1) & (y == 0), (x == 1) & (y == 1)

    def unpack(p: np.ndarray):
        att = p[:n] - p[:n].mean()  # centred: only differences between teams are identified
        dfn = p[n : 2 * n] - p[n : 2 * n].mean()
        return att, dfn, p[2 * n], p[2 * n + 1]

    def neg_log_lik(p: np.ndarray) -> float:
        att, dfn, ha, rho = unpack(p)
        eta_h = att[h] - dfn[a] + ha
        eta_a = att[a] - dfn[h]
        lam, mu = np.exp(eta_h), np.exp(eta_a)
        ll = x * eta_h - lam + y * eta_a - mu - log_fact
        tau = np.ones_like(lam)
        tau[m00] = 1 - lam[m00] * mu[m00] * rho
        tau[m01] = 1 + lam[m01] * rho
        tau[m10] = 1 + mu[m10] * rho
        tau[m11] = 1 - rho
        ll += np.log(np.clip(tau, 1e-10, None))
        penalty = ridge * (np.sum(att**2) + np.sum(dfn**2))
        return float(-(weights * ll).sum() + penalty)

    p0 = np.zeros(2 * n + 2)
    p0[2 * n] = 0.25
    bounds = [(None, None)] * (2 * n + 1) + [(-0.3, 0.3)]
    res = minimize(neg_log_lik, p0, method="L-BFGS-B", bounds=bounds)
    if not res.success and not np.isfinite(res.fun):
        raise RuntimeError(f"model fit failed: {res.message}")

    att, dfn, ha, rho = unpack(res.x)
    return DixonColes(
        attack={t: float(att[i]) for t, i in index.items()},
        defence={t: float(dfn[i]) for t, i in index.items()},
        home_adv=float(ha),
        rho=float(rho),
        half_life_days=half_life_days,
        n_matches=len(df),
        # Promoted sides are usually among the weakest: use the 25th percentile of ratings.
        default_attack=float(np.percentile(att, 25)),
        default_defence=float(np.percentile(dfn, 25)),
    )
