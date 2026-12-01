"""Walk-forward backtest: refit on past data only, predict the next block of matches.

Metrics (lower is better for all three):
- Brier: mean squared error of the (home, draw, away) probability vector
- RPS: ranked probability score, which respects that home > draw > away is an ordered scale
- log loss: -log(probability given to what actually happened)
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import model as dc

OUTCOMES = ["H", "D", "A"]


def walk_forward(
    matches: pd.DataFrame,
    season: int,
    refit_days: int = 28,
    half_life_days: float = 365.0,
    min_train_matches: int = 380,
    ridge: float = 1e-3,
) -> pd.DataFrame:
    """Predict every match of `season` using only matches played before each refit date."""
    df = matches.copy()
    df["date"] = pd.to_datetime(df["date"])
    target = df[df["season"] == season].sort_values("date")
    if target.empty:
        raise ValueError(f"no matches for season {season}")

    rows = []
    start = target["date"].min().normalize()
    end = target["date"].max()
    while start <= end:
        block_end = start + pd.Timedelta(days=refit_days)
        block = target[(target["date"] >= start) & (target["date"] < block_end)]
        train = df[df["date"] < start]
        if not block.empty and len(train) >= min_train_matches:
            fitted = dc.fit(train, as_of=start, half_life_days=half_life_days, ridge=ridge)
            for r in block.itertuples(index=False):
                ph, pd_, pa = fitted.outcome_probs(r.home_team, r.away_team)
                rows.append((r.date, r.season, r.home_team, r.away_team, ph, pd_, pa, r.result))
        start = block_end

    cols = ["date", "season", "home_team", "away_team", "p_home", "p_draw", "p_away", "result"]
    return pd.DataFrame(rows, columns=cols)


def baseline_probs(matches: pd.DataFrame, before: pd.Timestamp) -> tuple[float, float, float]:
    """Climatology: league-wide home/draw/away frequencies before `before`."""
    past = matches[pd.to_datetime(matches["date"]) < before]
    freq = past["result"].value_counts(normalize=True)
    return float(freq.get("H", 0)), float(freq.get("D", 0)), float(freq.get("A", 0))


def score(
    preds: pd.DataFrame,
    p_cols: tuple[str, str, str] = ("p_home", "p_draw", "p_away"),
) -> dict[str, float]:
    p = preds[list(p_cols)].to_numpy(dtype=float)
    p = p / p.sum(axis=1, keepdims=True)
    o = np.stack([(preds["result"] == k).to_numpy(dtype=float) for k in OUTCOMES], axis=1)
    brier = float(np.mean(np.sum((p - o) ** 2, axis=1)))
    cum_diff = np.cumsum(p, axis=1)[:, :2] - np.cumsum(o, axis=1)[:, :2]
    rps = float(np.mean(0.5 * np.sum(cum_diff**2, axis=1)))
    logloss = float(-np.mean(np.log(np.clip(np.sum(p * o, axis=1), 1e-12, None))))
    return {"n": len(preds), "brier": brier, "rps": rps, "log_loss": logloss}


def compare(
    preds: pd.DataFrame,
    matches: pd.DataFrame,
    spi: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Score the model, the climatology baseline and (if given) archived 538 forecasts.

    All rows are scored on the same matches so the numbers are comparable.
    """
    preds = preds.copy()
    preds["date"] = pd.to_datetime(preds["date"])
    matched = None
    if spi is not None and not spi.empty:
        total = len(preds)
        s = spi.rename(columns={"prob1": "s_home", "probtie": "s_draw", "prob2": "s_away"})
        # Join on season + teams, not date: each pairing is played once per season as the home
        # side, and dates can differ by a day between sources (kick-off times, postponements).
        preds = preds.merge(
            s[["season", "home_team", "away_team", "s_home", "s_draw", "s_away"]],
            on=["season", "home_team", "away_team"],
            how="inner",
        )
        if preds.empty:
            raise ValueError("no overlap between model predictions and 538 forecasts")
        matched = (len(preds), total)

    bh, bd, ba = baseline_probs(matches, preds["date"].min())
    preds["b_home"], preds["b_draw"], preds["b_away"] = bh, bd, ba

    table = {
        "plpredict model": score(preds),
        "climatology baseline": score(preds, ("b_home", "b_draw", "b_away")),
    }
    if "s_home" in preds.columns:
        table["538 SPI (archived)"] = score(preds, ("s_home", "s_draw", "s_away"))
    out = pd.DataFrame(table).T
    if matched is not None:
        out.attrs["matched_to_538"] = matched
    return out
