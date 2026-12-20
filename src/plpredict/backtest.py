"""Walk-forward backtest: refit on past data only, predict the next block of matches.

Metrics (lower is better for all three):
- Brier: mean squared error of the (home, draw, away) probability vector
- RPS: ranked probability score, which respects that home > draw > away is an ordered scale
- log loss: -log(probability given to what actually happened)
"""

from __future__ import annotations

import time
from collections.abc import Callable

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
    ridge: float = 1.0,
    promoted_prior: bool = False,
    prior_history: dict[int, list[tuple[float, float]]] | None = None,
) -> pd.DataFrame:
    """Predict every match of `season` using only matches played before each refit date.

    With `promoted_prior=True`, clubs promoted into `season` are pulled toward the average
    first-season rating of clubs promoted in *earlier* seasons instead of toward the league
    average (see `model.fit`). `prior_history` can be passed in to avoid recomputing it for
    every season; it must come from `model.first_season_ratings` on the same data.
    """
    matches_df = matches.copy()
    matches_df["date"] = pd.to_datetime(matches_df["date"])
    target_season = matches_df[matches_df["season"] == season].sort_values("date")
    if target_season.empty:
        raise ValueError(f"no matches for season {season}")

    promoted: set[str] = set()
    prior = None
    if promoted_prior:
        if prior_history is None:
            prior_history = dc.first_season_ratings(matches_df, half_life_days, ridge)
        prior = dc.promoted_prior_for(season, prior_history)
        if prior is not None:
            promoted = dc.promoted_clubs(matches_df, season)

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
            fitted = dc.fit(
                train,
                as_of=block_start,
                half_life_days=half_life_days,
                ridge=ridge,
                promoted=promoted,
                promoted_prior=prior,
            )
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


def early_season_mask(preds: pd.DataFrame, n_matches: int = 120) -> pd.Series:
    """True for the first `n_matches` predictions (by date) of each season.

    120 matches is about 12 matchweeks. This is the stretch where teams have few games this
    season, promoted clubs are rated from almost nothing, and an overconfident model hurts most.
    """
    ordered = preds.sort_values(["season", "date"])
    rank = ordered.groupby("season").cumcount()
    return (rank < n_matches).reindex(preds.index)


def _pooled_scores(
    frames: list[pd.DataFrame],
    matches: pd.DataFrame,
    early_matches: int,
    p_cols: tuple[str, str, str] | None,
) -> dict[str, float]:
    """Score several seasons pooled together, overall and for early-season matches only.

    With `p_cols=None` the model columns are used; otherwise the climatology baseline is
    attached per season (frequencies from before that season, so it never peeks ahead).
    """
    if not frames:
        return {}
    pooled = []
    for frame in frames:
        frame = frame.copy()
        frame["date"] = pd.to_datetime(frame["date"])
        if p_cols is not None:
            home, draw, away = baseline_probs(matches, frame["date"].min())
            frame["p_home"], frame["p_draw"], frame["p_away"] = home, draw, away
        frame["early"] = early_season_mask(frame, early_matches)
        pooled.append(frame)
    both = pd.concat(pooled, ignore_index=True)
    overall = score(both)
    early = score(both[both["early"]])
    return {
        "rps": overall["rps"],
        "log_loss": overall["log_loss"],
        "early_rps": early["rps"],
        "early_log_loss": early["log_loss"],
    }


def _format_duration(seconds: float) -> str:
    seconds = round(seconds)
    minutes, secs = divmod(seconds, 60)
    return f"{minutes}m{secs:02d}s" if minutes else f"{secs}s"


def _progress_line(
    done: int, total: int, ridge: float, half_life: float, took: float, elapsed: float
) -> str:
    remaining = elapsed / done * (total - done)
    return (
        f"[{done}/{total}] ridge={ridge:g} half-life={half_life:g}d  "
        f"took {_format_duration(took)}, elapsed {_format_duration(elapsed)}, "
        f"about {_format_duration(remaining)} left"
    )


def _predict_seasons(
    matches: pd.DataFrame,
    seasons: list[int],
    refit_days: int,
    half_life_days: float,
    ridge: float,
) -> list[pd.DataFrame]:
    """Walk-forward predictions for each season, skipping seasons with too little history."""
    frames = [
        walk_forward(
            matches, season, refit_days=refit_days, half_life_days=half_life_days, ridge=ridge
        )
        for season in seasons
    ]
    return [frame for frame in frames if not frame.empty]


def tune(
    matches: pd.DataFrame,
    tune_seasons: list[int],
    holdout_seasons: list[int],
    ridges: list[float],
    half_lives: list[float],
    refit_days: int = 28,
    early_matches: int = 120,
    progress: Callable[[str], None] | None = None,
) -> pd.DataFrame:
    """Grid-search ridge and half-life with walk-forward predictions.

    Settings are ranked on `tune_seasons` only. `holdout_seasons` are scored with the same
    settings but never used to rank them, so they show whether a winner generalises or just
    got lucky on the seasons it was picked from. A climatology row is included for reference.

    `progress`, if given, is called with a one-line status message as each setting finishes.
    """
    rows = []
    total = len(ridges) * len(half_lives)
    started = time.monotonic()
    for ridge in ridges:
        for half_life in half_lives:
            setting_started = time.monotonic()
            row: dict[str, float | str] = {"ridge": ridge, "half_life_days": half_life}
            for label, seasons in (("tune", tune_seasons), ("holdout", holdout_seasons)):
                frames = _predict_seasons(matches, seasons, refit_days, half_life, ridge)
                scores = _pooled_scores(frames, matches, early_matches, None)
                row.update({f"{label}_{key}": value for key, value in scores.items()})
            rows.append(row)
            if progress is not None:
                progress(
                    _progress_line(
                        len(rows), total, ridge, half_life,
                        time.monotonic() - setting_started, time.monotonic() - started,
                    )
                )

    if progress is not None:
        progress("scoring the climatology baseline...")
    baseline: dict[str, float | str] = {"ridge": float("nan"), "half_life_days": float("nan")}
    cols = ("p_home", "p_draw", "p_away")
    for label, seasons in (("tune", tune_seasons), ("holdout", holdout_seasons)):
        frames = _predict_seasons(matches, seasons, refit_days, 365.0, 1e-3)
        scores = _pooled_scores(frames, matches, early_matches, cols)
        baseline.update({f"{label}_{key}": value for key, value in scores.items()})

    table = pd.DataFrame(rows).sort_values("tune_rps").reset_index(drop=True)
    table.attrs["climatology"] = baseline
    return table


def _per_match_scores(preds: pd.DataFrame) -> pd.DataFrame:
    """RPS and log loss for every prediction, so two models can be compared match by match."""
    probs = preds[["p_home", "p_draw", "p_away"]].to_numpy(dtype=float)
    probs = probs / probs.sum(axis=1, keepdims=True)
    outcomes = np.stack([(preds["result"] == code).to_numpy(dtype=float) for code in OUTCOMES], axis=1)
    cum_diff = np.cumsum(probs, axis=1)[:, :2] - np.cumsum(outcomes, axis=1)[:, :2]
    return pd.DataFrame(
        {
            "rps": 0.5 * np.sum(cum_diff**2, axis=1),
            "log_loss": -np.log(np.clip(np.sum(probs * outcomes, axis=1), 1e-12, None)),
        },
        index=preds.index,
    )


def _block_bootstrap_ci(
    diff: np.ndarray, blocks: np.ndarray, n_boot: int, seed: int = 0
) -> tuple[float, float]:
    """95% interval for mean(diff), resampling whole blocks (a season-week) with replacement.

    Matches in the same week share form and fixtures, so they are not independent; resampling
    blocks keeps that dependence and gives an honest, wider interval than resampling matches.
    """
    rng = np.random.default_rng(seed)
    codes, inverse = np.unique(blocks, return_inverse=True)
    sums = np.bincount(inverse, weights=diff, minlength=len(codes))
    counts = np.bincount(inverse, minlength=len(codes)).astype(float)
    picks = rng.integers(0, len(codes), size=(n_boot, len(codes)))
    means = sums[picks].sum(axis=1) / counts[picks].sum(axis=1)
    low, high = np.percentile(means, [2.5, 97.5])
    return float(low), float(high)


def compare_priors(
    matches: pd.DataFrame,
    seasons: list[int],
    refit_days: int = 28,
    half_life_days: float = 365.0,
    ridge: float = 1.0,
    early_matches: int = 120,
    n_boot: int = 2000,
    progress: Callable[[str], None] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Old rule vs promoted-club prior on the same matches, with paired block-bootstrap intervals.

    Returns (table, priors). `table` has one row per slice and metric; `diff` is old minus new,
    so a positive number means the promoted prior scored better. `priors` lists the prior
    (attack, defence) learned for each season, built only from earlier seasons.
    """
    say = progress or (lambda _msg: None)
    say("estimating first-season ratings of past promoted clubs...")
    history = dc.first_season_ratings(matches, half_life_days, ridge)
    matches_df = matches.copy()
    matches_df["date"] = pd.to_datetime(matches_df["date"])

    frames = []
    prior_rows = []
    for season in seasons:
        say(f"season {season}: predicting with both rules...")
        old = walk_forward(matches, season, refit_days, half_life_days, ridge=ridge)
        new = walk_forward(
            matches, season, refit_days, half_life_days, ridge=ridge,
            promoted_prior=True, prior_history=history,
        )
        if old.empty or new.empty:
            continue
        prior = dc.promoted_prior_for(season, history)
        prior_rows.append(
            {
                "season": season,
                "prior_attack": None if prior is None else prior[0],
                "prior_defence": None if prior is None else prior[1],
                "n_promoted_seen": sum(len(v) for s, v in history.items() if s < season),
            }
        )
        keys = ["season", "home_team", "away_team"]
        both = old.merge(new[[*keys, "p_home", "p_draw", "p_away"]], on=keys, suffixes=("", "_new"))
        promoted = dc.promoted_clubs(matches_df, season)
        both["involves_promoted"] = both["home_team"].isin(promoted) | both["away_team"].isin(promoted)
        both["early"] = early_season_mask(both, early_matches)
        both["week"] = (both["date"] - both["date"].min()).dt.days // 7
        frames.append(both)
    if not frames:
        raise ValueError("no seasons could be predicted with both rules")

    data = pd.concat(frames, ignore_index=True)
    old_scores = _per_match_scores(data)
    new_scores = _per_match_scores(
        data.assign(p_home=data["p_home_new"], p_draw=data["p_draw_new"], p_away=data["p_away_new"])
    )
    blocks = (data["season"].astype(str) + "-" + data["week"].astype(str)).to_numpy()

    slices = {
        "all matches": np.ones(len(data), dtype=bool),
        f"first {early_matches} of each season": data["early"].to_numpy(),
        "involving a promoted club": data["involves_promoted"].to_numpy(),
        "promoted club, early season": (data["early"] & data["involves_promoted"]).to_numpy(),
        "no promoted club": (~data["involves_promoted"]).to_numpy(),
    }
    rows = []
    for name, mask in slices.items():
        if not mask.any():
            continue
        for metric in ("rps", "log_loss"):
            a = old_scores.loc[mask, metric].to_numpy()
            b = new_scores.loc[mask, metric].to_numpy()
            low, high = _block_bootstrap_ci(a - b, blocks[mask], n_boot)
            rows.append(
                {
                    "slice": name,
                    "metric": metric,
                    "n": int(mask.sum()),
                    "old_rule": float(a.mean()),
                    "promoted_prior": float(b.mean()),
                    "diff": float((a - b).mean()),
                    "ci_low": low,
                    "ci_high": high,
                }
            )
    return pd.DataFrame(rows), pd.DataFrame(prior_rows)
