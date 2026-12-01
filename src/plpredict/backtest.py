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
    matches_df = matches.copy()
    matches_df["date"] = pd.to_datetime(matches_df["date"])
    target_season = matches_df[matches_df["season"] == season].sort_values("date")
    if target_season.empty:
        raise ValueError(f"no matches for season {season}")

    prediction_rows = []
    block_start = target_season["date"].min().normalize()
    season_end = target_season["date"].max()

    while block_start <= season_end:
        block_end = block_start + pd.Timedelta(days=refit_days)
        block = target_season[
            (target_season["date"] >= block_start) & (target_season["date"] < block_end)
        ]
        train = matches_df[matches_df["date"] < block_start]
        if not block.empty and len(train) >= min_train_matches:
            fitted = dc.fit(train, as_of=block_start, half_life_days=half_life_days, ridge=ridge)
            for match in block.itertuples(index=False):
                p_home, p_draw, p_away = fitted.outcome_probs(match.home_team, match.away_team)
                prediction_rows.append(
                    (
                        match.date,
                        match.season,
                        match.home_team,
                        match.away_team,
                        p_home,
                        p_draw,
                        p_away,
                        match.result,
                    )
                )
        block_start = block_end

    columns = ["date", "season", "home_team", "away_team", "p_home", "p_draw", "p_away", "result"]
    return pd.DataFrame(prediction_rows, columns=columns)


def baseline_probs(matches: pd.DataFrame, before: pd.Timestamp) -> tuple[float, float, float]:
    """Climatology: league-wide home/draw/away frequencies before `before`."""
    past_matches = matches[pd.to_datetime(matches["date"]) < before]
    freq = past_matches["result"].value_counts(normalize=True)
    return float(freq.get("H", 0)), float(freq.get("D", 0)), float(freq.get("A", 0))


def score(
    preds: pd.DataFrame,
    p_cols: tuple[str, str, str] = ("p_home", "p_draw", "p_away"),
) -> dict[str, float]:
    """Compute Brier score, Ranked Probability Score (RPS), and log loss."""
    probs = preds[list(p_cols)].to_numpy(dtype=float)
    probs = probs / probs.sum(axis=1, keepdims=True)
    outcomes = np.stack([(preds["result"] == code).to_numpy(dtype=float) for code in OUTCOMES], axis=1)

    brier = float(np.mean(np.sum((probs - outcomes) ** 2, axis=1)))
    cum_diff = np.cumsum(probs, axis=1)[:, :2] - np.cumsum(outcomes, axis=1)[:, :2]
    rps = float(np.mean(0.5 * np.sum(cum_diff**2, axis=1)))
    logloss = float(-np.mean(np.log(np.clip(np.sum(probs * outcomes, axis=1), 1e-12, None))))
    return {"n": len(preds), "brier": brier, "rps": rps, "log_loss": logloss}


def compare(
    preds: pd.DataFrame,
    matches: pd.DataFrame,
    spi: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Score the model, the climatology baseline and (if given) archived 538 forecasts.

    All rows are scored on the same matches so the numbers are comparable.
    """
    scored = preds.copy()
    scored["date"] = pd.to_datetime(scored["date"])
    matched = None

    if spi is not None and not spi.empty:
        total = len(scored)
        spi_renamed = spi.rename(
            columns={"prob1": "s_home", "probtie": "s_draw", "prob2": "s_away"}
        )
        # Join on season + teams, not date: each pairing is played once per season as the home
        # side, and dates can differ by a day between sources (kick-off times, postponements).
        scored = scored.merge(
            spi_renamed[["season", "home_team", "away_team", "s_home", "s_draw", "s_away"]],
            on=["season", "home_team", "away_team"],
            how="inner",
        )
        if scored.empty:
            raise ValueError("no overlap between model predictions and 538 forecasts")
        matched = (len(scored), total)

    base_home, base_draw, base_away = baseline_probs(matches, scored["date"].min())
    scored["b_home"], scored["b_draw"], scored["b_away"] = base_home, base_draw, base_away

    comparison = {
        "plpredict model": score(scored),
        "climatology baseline": score(scored, ("b_home", "b_draw", "b_away")),
    }
    if "s_home" in scored.columns:
        comparison["538 SPI (archived)"] = score(scored, ("s_home", "s_draw", "s_away"))

    summary = pd.DataFrame(comparison).T
    if matched is not None:
        summary.attrs["matched_to_538"] = matched
    return summary


def calibration_bins(
    preds: pd.DataFrame,
    p_cols: tuple[str, str, str] = ("p_home", "p_draw", "p_away"),
    n_bins: int = 10,
) -> dict:
    """Reliability diagram bins and Expected Calibration Error (ECE) over H/D/A outcomes."""
    if preds.empty:
        return {"ece": 0.0, "n_outcomes": 0, "bins": []}

    probs_matrix = preds[list(p_cols)].to_numpy(dtype=float)
    probs_matrix = probs_matrix / probs_matrix.sum(axis=1, keepdims=True)
    outcomes_matrix = np.stack(
        [(preds["result"] == code).to_numpy(dtype=float) for code in OUTCOMES], axis=1
    )

    flat_probs = probs_matrix.ravel()
    flat_outcomes = outcomes_matrix.ravel()
    edges = np.linspace(0.0, 1.0, n_bins + 1)

    bins = []
    ece = 0.0
    total = len(flat_probs)
    for idx in range(n_bins):
        bin_low, bin_high = float(edges[idx]), float(edges[idx + 1])
        in_bin = (flat_probs >= bin_low) & (
            flat_probs <= bin_high if idx == n_bins - 1 else flat_probs < bin_high
        )
        count = int(in_bin.sum())
        if count == 0:
            continue
        mean_pred = float(flat_probs[in_bin].mean())
        obs_freq = float(flat_outcomes[in_bin].mean())
        ece += (count / total) * abs(obs_freq - mean_pred)
        bins.append(
            {
                "bin_low": round(bin_low, 2),
                "bin_high": round(bin_high, 2),
                "count": count,
                "mean_pred": round(mean_pred, 4),
                "obs_freq": round(obs_freq, 4),
            }
        )
    return {"ece": round(float(ece), 4), "n_outcomes": total, "bins": bins}
