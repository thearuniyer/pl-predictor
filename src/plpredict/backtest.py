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
MODEL_PROBABILITY_COLUMNS = ("p_home", "p_draw", "p_away")
PREDICTION_COLUMNS = [
    "date",
    "season",
    "home_team",
    "away_team",
    "p_home",
    "p_draw",
    "p_away",
    "result",
]
LOG_LOSS_PROBABILITY_FLOOR = 1e-12
# Fit settings for the climatology reference row in `tune`: its ratings are never used, so any
# valid values do. A near-zero ridge keeps the fit cheap and well behaved.
CLIMATOLOGY_HALF_LIFE_DAYS = 365.0
CLIMATOLOGY_RIDGE = 1e-3


# --- shared helpers -----------------------------------------------------------------------------


def _normalised_probabilities(preds: pd.DataFrame, p_cols: tuple[str, str, str]) -> np.ndarray:
    """Home/draw/away probabilities as an array whose rows sum to exactly 1."""
    probabilities = preds[list(p_cols)].to_numpy(dtype=float)
    return probabilities / probabilities.sum(axis=1, keepdims=True)


def _outcome_matrix(preds: pd.DataFrame) -> np.ndarray:
    """One row per match with a 1 in the column of what happened (home, draw or away)."""
    return np.stack([(preds["result"] == code).to_numpy(dtype=float) for code in OUTCOMES], axis=1)


def _rps_per_match(probabilities: np.ndarray, outcomes: np.ndarray) -> np.ndarray:
    cumulative_gap = np.cumsum(probabilities, axis=1)[:, :2] - np.cumsum(outcomes, axis=1)[:, :2]
    return 0.5 * np.sum(cumulative_gap**2, axis=1)


def _log_loss_per_match(probabilities: np.ndarray, outcomes: np.ndarray) -> np.ndarray:
    probability_of_what_happened = np.sum(probabilities * outcomes, axis=1)
    return -np.log(np.clip(probability_of_what_happened, LOG_LOSS_PROBABILITY_FLOOR, None))


# --- walk-forward predictions -------------------------------------------------------------------


def _promoted_club_prior(
    matches: pd.DataFrame,
    season: int,
    half_life_days: float,
    ridge: float,
    prior_history: dict[int, list[tuple[float, float]]] | None,
) -> tuple[set[str], tuple[float, float] | None]:
    """Clubs promoted into `season` and the prior to start them from (None: use the old rule)."""
    if prior_history is None:
        prior_history = dc.first_season_ratings(matches, half_life_days, ridge)
    prior = dc.promoted_prior_for(season, prior_history)
    if prior is None:
        return set(), None
    return dc.promoted_clubs(matches, season), prior


def _predict_block(fitted: dc.DixonColes, block: pd.DataFrame) -> list[tuple]:
    rows = []
    for match in block.itertuples(index=False):
        p_home, p_draw, p_away = fitted.outcome_probs(match.home_team, match.away_team)
        rows.append(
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
    return rows


def _predict_in_blocks(
    all_matches: pd.DataFrame,
    target_season: pd.DataFrame,
    refit_days: int,
    min_train_matches: int,
    fit_settings: dict,
) -> list[tuple]:
    """Refit every `refit_days` on earlier matches only, then predict that block of matches."""
    prediction_rows = []
    block_start = target_season["date"].min().normalize()
    season_end = target_season["date"].max()
    while block_start <= season_end:
        block_end = block_start + pd.Timedelta(days=refit_days)
        is_in_block = (target_season["date"] >= block_start) & (target_season["date"] < block_end)
        block = target_season[is_in_block]
        training_matches = all_matches[all_matches["date"] < block_start]

        has_enough_history = len(training_matches) >= min_train_matches
        if not block.empty and has_enough_history:
            fitted = dc.fit(training_matches, as_of=block_start, **fit_settings)
            prediction_rows.extend(_predict_block(fitted, block))
        block_start = block_end
    return prediction_rows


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
    all_matches = matches.copy()
    all_matches["date"] = pd.to_datetime(all_matches["date"])
    target_season = all_matches[all_matches["season"] == season].sort_values("date")
    if target_season.empty:
        raise ValueError(f"no matches for season {season}")

    promoted: set[str] = set()
    prior = None
    if promoted_prior:
        promoted, prior = _promoted_club_prior(
            all_matches, season, half_life_days, ridge, prior_history
        )

    fit_settings = {
        "half_life_days": half_life_days,
        "ridge": ridge,
        "promoted": promoted,
        "promoted_prior": prior,
    }
    prediction_rows = _predict_in_blocks(
        all_matches, target_season, refit_days, min_train_matches, fit_settings
    )
    return pd.DataFrame(prediction_rows, columns=PREDICTION_COLUMNS)


# --- scoring ------------------------------------------------------------------------------------


def baseline_probs(matches: pd.DataFrame, before: pd.Timestamp) -> tuple[float, float, float]:
    """Climatology: league-wide home/draw/away frequencies before `before`."""
    past_matches = matches[pd.to_datetime(matches["date"]) < before]
    frequencies = past_matches["result"].value_counts(normalize=True)
    return (
        float(frequencies.get("H", 0)),
        float(frequencies.get("D", 0)),
        float(frequencies.get("A", 0)),
    )


def score(
    preds: pd.DataFrame,
    p_cols: tuple[str, str, str] = MODEL_PROBABILITY_COLUMNS,
) -> dict[str, float]:
    """Compute Brier score, Ranked Probability Score (RPS), and log loss."""
    probabilities = _normalised_probabilities(preds, p_cols)
    outcomes = _outcome_matrix(preds)

    brier = float(np.mean(np.sum((probabilities - outcomes) ** 2, axis=1)))
    rps = float(np.mean(_rps_per_match(probabilities, outcomes)))
    log_loss = float(np.mean(_log_loss_per_match(probabilities, outcomes)))
    return {"n": len(preds), "brier": brier, "rps": rps, "log_loss": log_loss}


def cumulative_skill(preds: pd.DataFrame, matches: pd.DataFrame) -> np.ndarray:
    """After each match, how much better the model's total RPS is than the climatology baseline.

    1 - model_total / baseline_total, so 0.07 means 7% better. Matches are taken in date order.
    """
    ordered = preds.assign(date=pd.to_datetime(preds["date"]))
    ordered = ordered.sort_values(["date", "home_team"], kind="stable")
    outcomes = _outcome_matrix(ordered)

    model_rps = _rps_per_match(
        _normalised_probabilities(ordered, MODEL_PROBABILITY_COLUMNS), outcomes
    )
    baseline = baseline_probs(matches, ordered["date"].min())
    baseline_probabilities = np.tile(np.array(baseline), (len(ordered), 1))
    baseline_rps = _rps_per_match(baseline_probabilities, outcomes)

    return 1 - np.cumsum(model_rps) / np.cumsum(baseline_rps)


def _attach_spi_forecasts(
    scored: pd.DataFrame, spi: pd.DataFrame
) -> tuple[pd.DataFrame, tuple[int, int]]:
    """Add the archived 538 probabilities. Returns the matched frame and (matched, total)."""
    total = len(scored)
    spi_renamed = spi.rename(columns={"prob1": "s_home", "probtie": "s_draw", "prob2": "s_away"})
    # Join on season + teams, not date: each pairing is played once per season as the home
    # side, and dates can differ by a day between sources (kick-off times, postponements).
    matched = scored.merge(
        spi_renamed[["season", "home_team", "away_team", "s_home", "s_draw", "s_away"]],
        on=["season", "home_team", "away_team"],
        how="inner",
    )
    if matched.empty:
        raise ValueError("no overlap between model predictions and 538 forecasts")
    return matched, (len(matched), total)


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

    matched_to_spi = None
    has_spi_forecasts = spi is not None and not spi.empty
    if has_spi_forecasts:
        scored, matched_to_spi = _attach_spi_forecasts(scored, spi)

    base_home, base_draw, base_away = baseline_probs(matches, scored["date"].min())
    scored["b_home"], scored["b_draw"], scored["b_away"] = base_home, base_draw, base_away

    comparison = {
        "plpredict model": score(scored),
        "climatology baseline": score(scored, ("b_home", "b_draw", "b_away")),
    }
    if has_spi_forecasts:
        comparison["538 SPI (archived)"] = score(scored, ("s_home", "s_draw", "s_away"))

    summary = pd.DataFrame(comparison).T
    if matched_to_spi is not None:
        summary.attrs["matched_to_538"] = matched_to_spi
    return summary


# --- calibration --------------------------------------------------------------------------------


def _calibration_bin_mask(
    flat_probabilities: np.ndarray, edges: np.ndarray, bin_index: int
) -> np.ndarray:
    bin_low, bin_high = float(edges[bin_index]), float(edges[bin_index + 1])
    is_last_bin = bin_index == len(edges) - 2
    # Only the last bin includes its upper edge, so a probability of exactly 1.0 is counted once.
    if is_last_bin:
        return (flat_probabilities >= bin_low) & (flat_probabilities <= bin_high)
    return (flat_probabilities >= bin_low) & (flat_probabilities < bin_high)


def calibration_bins(
    preds: pd.DataFrame,
    p_cols: tuple[str, str, str] = MODEL_PROBABILITY_COLUMNS,
    n_bins: int = 10,
) -> dict:
    """Reliability diagram bins and Expected Calibration Error (ECE) over H/D/A outcomes."""
    if preds.empty:
        return {"ece": 0.0, "n_outcomes": 0, "bins": []}

    flat_probabilities = _normalised_probabilities(preds, p_cols).ravel()
    flat_outcomes = _outcome_matrix(preds).ravel()
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    total = len(flat_probabilities)

    bins = []
    ece = 0.0
    for bin_index in range(n_bins):
        in_bin = _calibration_bin_mask(flat_probabilities, edges, bin_index)
        count = int(in_bin.sum())
        if count == 0:
            continue

        mean_predicted = float(flat_probabilities[in_bin].mean())
        observed_frequency = float(flat_outcomes[in_bin].mean())
        ece += (count / total) * abs(observed_frequency - mean_predicted)
        bins.append(
            {
                "bin_low": round(float(edges[bin_index]), 2),
                "bin_high": round(float(edges[bin_index + 1]), 2),
                "count": count,
                "mean_pred": round(mean_predicted, 4),
                "obs_freq": round(observed_frequency, 4),
            }
        )
    return {"ece": round(float(ece), 4), "n_outcomes": total, "bins": bins}


def early_season_mask(preds: pd.DataFrame, n_matches: int = 120) -> pd.Series:
    """True for the first `n_matches` predictions (by date) of each season.

    120 matches is about 12 matchweeks. This is the stretch where teams have few games this
    season, promoted clubs are rated from almost nothing, and an overconfident model hurts most.
    """
    ordered = preds.sort_values(["season", "date"])
    position_in_season = ordered.groupby("season").cumcount()
    return (position_in_season < n_matches).reindex(preds.index)


# --- tuning -------------------------------------------------------------------------------------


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

    pooled_frames = []
    for original in frames:
        frame = original.copy()
        frame["date"] = pd.to_datetime(frame["date"])
        if p_cols is not None:
            home, draw, away = baseline_probs(matches, frame["date"].min())
            frame["p_home"], frame["p_draw"], frame["p_away"] = home, draw, away
        frame["early"] = early_season_mask(frame, early_matches)
        pooled_frames.append(frame)

    pooled = pd.concat(pooled_frames, ignore_index=True)
    overall = score(pooled)
    early = score(pooled[pooled["early"]])
    return {
        "rps": overall["rps"],
        "log_loss": overall["log_loss"],
        "early_rps": early["rps"],
        "early_log_loss": early["log_loss"],
    }


def _format_duration(seconds: float) -> str:
    whole_seconds = round(seconds)
    minutes, remaining_seconds = divmod(whole_seconds, 60)
    if minutes:
        return f"{minutes}m{remaining_seconds:02d}s"
    return f"{remaining_seconds}s"


def _progress_line(
    done: int, total: int, ridge: float, half_life: float, took: float, elapsed: float
) -> str:
    estimated_remaining = elapsed / done * (total - done)
    return (
        f"[{done}/{total}] ridge={ridge:g} half-life={half_life:g}d  "
        f"took {_format_duration(took)}, elapsed {_format_duration(elapsed)}, "
        f"about {_format_duration(estimated_remaining)} left"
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


def _scores_for_season_groups(
    matches: pd.DataFrame,
    season_groups: dict[str, list[int]],
    refit_days: int,
    half_life_days: float,
    ridge: float,
    early_matches: int,
    baseline_columns: tuple[str, str, str] | None,
) -> dict[str, float]:
    """Pooled scores for each group of seasons, with the group name as a column prefix."""
    scores: dict[str, float] = {}
    for group_name, seasons in season_groups.items():
        frames = _predict_seasons(matches, seasons, refit_days, half_life_days, ridge)
        group_scores = _pooled_scores(frames, matches, early_matches, baseline_columns)
        scores.update({f"{group_name}_{metric}": value for metric, value in group_scores.items()})
    return scores


def _climatology_row(
    matches: pd.DataFrame,
    season_groups: dict[str, list[int]],
    refit_days: int,
    early_matches: int,
) -> dict[str, float | str]:
    row: dict[str, float | str] = {"ridge": float("nan"), "half_life_days": float("nan")}
    row.update(
        _scores_for_season_groups(
            matches,
            season_groups,
            refit_days,
            CLIMATOLOGY_HALF_LIFE_DAYS,
            CLIMATOLOGY_RIDGE,
            early_matches,
            MODEL_PROBABILITY_COLUMNS,
        )
    )
    return row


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
    say = progress or (lambda _message: None)
    season_groups = {"tune": tune_seasons, "holdout": holdout_seasons}
    total_settings = len(ridges) * len(half_lives)
    grid_started = time.monotonic()

    rows = []
    for ridge in ridges:
        for half_life in half_lives:
            setting_started = time.monotonic()
            row: dict[str, float | str] = {"ridge": ridge, "half_life_days": half_life}
            row.update(
                _scores_for_season_groups(
                    matches, season_groups, refit_days, half_life, ridge, early_matches, None
                )
            )
            rows.append(row)
            say(
                _progress_line(
                    len(rows),
                    total_settings,
                    ridge,
                    half_life,
                    took=time.monotonic() - setting_started,
                    elapsed=time.monotonic() - grid_started,
                )
            )

    say("scoring the climatology baseline...")
    table = pd.DataFrame(rows).sort_values("tune_rps").reset_index(drop=True)
    table.attrs["climatology"] = _climatology_row(matches, season_groups, refit_days, early_matches)
    return table


# --- old rule vs promoted-club prior ------------------------------------------------------------


def _per_match_scores(preds: pd.DataFrame) -> pd.DataFrame:
    """RPS and log loss for every prediction, so two models can be compared match by match."""
    probabilities = _normalised_probabilities(preds, MODEL_PROBABILITY_COLUMNS)
    outcomes = _outcome_matrix(preds)
    return pd.DataFrame(
        {
            "rps": _rps_per_match(probabilities, outcomes),
            "log_loss": _log_loss_per_match(probabilities, outcomes),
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
    block_names, block_of_each_match = np.unique(blocks, return_inverse=True)
    n_blocks = len(block_names)
    block_sums = np.bincount(block_of_each_match, weights=diff, minlength=n_blocks)
    block_sizes = np.bincount(block_of_each_match, minlength=n_blocks).astype(float)

    resampled_blocks = rng.integers(0, n_blocks, size=(n_boot, n_blocks))
    resampled_means = block_sums[resampled_blocks].sum(axis=1) / block_sizes[resampled_blocks].sum(
        axis=1
    )
    low, high = np.percentile(resampled_means, [2.5, 97.5])
    return float(low), float(high)


def _predict_with_both_rules(
    matches: pd.DataFrame,
    season: int,
    history: dict[int, list[tuple[float, float]]],
    refit_days: int,
    half_life_days: float,
    ridge: float,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    old_rule = walk_forward(matches, season, refit_days, half_life_days, ridge=ridge)
    promoted_prior = walk_forward(
        matches,
        season,
        refit_days,
        half_life_days,
        ridge=ridge,
        promoted_prior=True,
        prior_history=history,
    )
    return old_rule, promoted_prior


def _prior_summary_row(season: int, history: dict[int, list[tuple[float, float]]]) -> dict:
    prior = dc.promoted_prior_for(season, history)
    n_promoted_seen = sum(
        len(ratings) for history_season, ratings in history.items() if history_season < season
    )
    return {
        "season": season,
        "prior_attack": None if prior is None else prior[0],
        "prior_defence": None if prior is None else prior[1],
        "n_promoted_seen": n_promoted_seen,
    }


def _pair_predictions(
    old_rule: pd.DataFrame,
    promoted_prior: pd.DataFrame,
    matches: pd.DataFrame,
    season: int,
    early_matches: int,
) -> pd.DataFrame:
    """One row per match holding both rules' probabilities, plus the slice flags."""
    match_keys = ["season", "home_team", "away_team"]
    new_probabilities = promoted_prior[[*match_keys, *MODEL_PROBABILITY_COLUMNS]]
    paired = old_rule.merge(new_probabilities, on=match_keys, suffixes=("", "_new"))

    promoted = dc.promoted_clubs(matches, season)
    paired["involves_promoted"] = paired["home_team"].isin(promoted) | paired["away_team"].isin(
        promoted
    )
    paired["early"] = early_season_mask(paired, early_matches)
    paired["week"] = (paired["date"] - paired["date"].min()).dt.days // 7
    return paired


def _slice_masks(data: pd.DataFrame, early_matches: int) -> dict[str, np.ndarray]:
    is_early = data["early"].to_numpy()
    involves_promoted = data["involves_promoted"].to_numpy()
    return {
        "all matches": np.ones(len(data), dtype=bool),
        f"first {early_matches} of each season": is_early,
        "involving a promoted club": involves_promoted,
        "promoted club, early season": is_early & involves_promoted,
        "no promoted club": ~involves_promoted,
    }


def _slice_comparison_rows(data: pd.DataFrame, early_matches: int, n_boot: int) -> list[dict]:
    old_scores = _per_match_scores(data)
    new_probabilities = data.assign(
        p_home=data["p_home_new"], p_draw=data["p_draw_new"], p_away=data["p_away_new"]
    )
    new_scores = _per_match_scores(new_probabilities)
    blocks = (data["season"].astype(str) + "-" + data["week"].astype(str)).to_numpy()

    rows = []
    for slice_name, mask in _slice_masks(data, early_matches).items():
        if not mask.any():
            continue
        for metric in ("rps", "log_loss"):
            old_values = old_scores.loc[mask, metric].to_numpy()
            new_values = new_scores.loc[mask, metric].to_numpy()
            difference = old_values - new_values
            ci_low, ci_high = _block_bootstrap_ci(difference, blocks[mask], n_boot)
            rows.append(
                {
                    "slice": slice_name,
                    "metric": metric,
                    "n": int(mask.sum()),
                    "old_rule": float(old_values.mean()),
                    "promoted_prior": float(new_values.mean()),
                    "diff": float(difference.mean()),
                    "ci_low": ci_low,
                    "ci_high": ci_high,
                }
            )
    return rows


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
    say = progress or (lambda _message: None)
    say("estimating first-season ratings of past promoted clubs...")
    history = dc.first_season_ratings(matches, half_life_days, ridge)
    dated_matches = matches.copy()
    dated_matches["date"] = pd.to_datetime(dated_matches["date"])

    paired_seasons = []
    prior_rows = []
    for season in seasons:
        say(f"season {season}: predicting with both rules...")
        old_rule, promoted_prior = _predict_with_both_rules(
            matches, season, history, refit_days, half_life_days, ridge
        )
        if old_rule.empty or promoted_prior.empty:
            continue
        prior_rows.append(_prior_summary_row(season, history))
        paired_seasons.append(
            _pair_predictions(old_rule, promoted_prior, dated_matches, season, early_matches)
        )
    if not paired_seasons:
        raise ValueError("no seasons could be predicted with both rules")

    data = pd.concat(paired_seasons, ignore_index=True)
    rows = _slice_comparison_rows(data, early_matches, n_boot)
    return pd.DataFrame(rows), pd.DataFrame(prior_rows)
