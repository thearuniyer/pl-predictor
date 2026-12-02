"""Model tests on synthetic leagues, where the true team strengths are known."""

import numpy as np
import pandas as pd
import pytest

from plpredict import backtest, model, simulate

N_TEAMS = 20
HOME_ADV = 0.3


def synthetic_league(n_seasons=3, seed=7, first_season=2020, truncate_last=None):
    """Double round-robin seasons drawn from known attack/defence strengths."""
    rng = np.random.default_rng(seed)
    teams = [f"Team {i:02d}" for i in range(N_TEAMS)]
    attack = rng.normal(0, 0.3, N_TEAMS)
    defence = rng.normal(0, 0.3, N_TEAMS)
    attack -= attack.mean()
    defence -= defence.mean()
    pairs = [(i, j) for i in range(N_TEAMS) for j in range(N_TEAMS) if i != j]

    rows = []
    for s in range(n_seasons):
        season = first_season + s
        start = pd.Timestamp(f"{season}-08-15")
        order = rng.permutation(len(pairs))
        for k, idx in enumerate(order):
            i, j = pairs[idx]
            lam = np.exp(0.1 + attack[i] - defence[j] + HOME_ADV)
            mu = np.exp(0.1 + attack[j] - defence[i])
            hg, ag = int(rng.poisson(lam)), int(rng.poisson(mu))
            rows.append(
                {
                    "date": (start + pd.Timedelta(days=7 * (k // 10))).date(),
                    "season": season,
                    "home_team": teams[i],
                    "away_team": teams[j],
                    "home_goals": hg,
                    "away_goals": ag,
                    "result": "H" if hg > ag else "A" if hg < ag else "D",
                }
            )
    df = pd.DataFrame(rows)
    if truncate_last is not None:
        last = df[df["season"] == first_season + n_seasons - 1].head(truncate_last)
        df = pd.concat([df[df["season"] < first_season + n_seasons - 1], last])
    return df.reset_index(drop=True), teams, attack, defence


@pytest.fixture(scope="module")
def league():
    return synthetic_league()


@pytest.fixture(scope="module")
def fitted(league):
    df, *_ = league
    return model.fit(df, half_life_days=10_000)  # effectively no decay: data is stationary


def test_fit_recovers_true_strengths(league, fitted):
    _, teams, attack, defence = league
    fit_att = np.array([fitted.attack[t] for t in teams])
    fit_def = np.array([fitted.defence[t] for t in teams])
    assert np.corrcoef(fit_att, attack)[0, 1] > 0.75
    assert np.corrcoef(fit_def, defence)[0, 1] > 0.75


def test_fit_recovers_home_advantage(fitted):
    assert 0.15 < fitted.home_adv < 0.45


def test_ratings_are_centred(fitted):
    assert abs(np.mean(list(fitted.attack.values()))) < 1e-9
    assert abs(np.mean(list(fitted.defence.values()))) < 1e-9


def test_score_matrix_is_a_distribution(fitted):
    m = fitted.score_matrix("Team 00", "Team 01")
    assert m.min() >= 0
    assert m.sum() == pytest.approx(1.0)


def test_outcome_probs_sum_to_one_and_favour_the_stronger_side(league, fitted):
    _, teams, attack, defence = league
    strength = attack + defence
    best, worst = teams[int(strength.argmax())], teams[int(strength.argmin())]
    ph, pdraw, pa = fitted.outcome_probs(best, worst)
    assert ph + pdraw + pa == pytest.approx(1.0)
    assert ph > pa
    ph2, _, pa2 = fitted.outcome_probs(worst, best)
    assert pa2 > ph2 - 0.2  # home advantage helps, but not enough to flip a big gap


def test_unknown_team_gets_default_rating(fitted):
    ph, pdraw, pa = fitted.outcome_probs("Promoted FC", "Team 00")
    assert ph + pdraw + pa == pytest.approx(1.0)


def test_fit_ignores_matches_on_or_after_as_of(league):
    df, *_ = league
    cutoff = pd.Timestamp("2021-08-15")
    fitted = model.fit(df, as_of=cutoff)
    assert fitted.n_matches == (pd.to_datetime(df["date"]) < cutoff).sum()


def test_fit_needs_enough_data():
    with pytest.raises(ValueError):
        model.fit(pd.DataFrame(columns=["date", "home_team", "away_team", "home_goals", "away_goals"]))


def test_simulation_probabilities_are_consistent(league, fitted):
    df, teams, *_ = league
    played = df[df["season"] == 2022].head(190)
    table = simulate.simulate_season(fitted, played, teams, n_sims=2000, seed=1)
    assert table["p_title"].sum() == pytest.approx(1.0)
    assert table["p_top4"].sum() == pytest.approx(4.0)
    assert table["p_relegation"].sum() == pytest.approx(3.0)
    assert table.attrs["fixtures_remaining"] == 380 - 190


def test_stronger_teams_win_the_title_more_often(league, fitted):
    df, teams, attack, defence = league
    table = simulate.simulate_season(fitted, df.iloc[0:0], teams, n_sims=3000, seed=2)
    strongest = teams[int((attack + defence).argmax())]
    weakest = teams[int((attack + defence).argmin())]
    p = table.set_index("team")
    assert p.loc[strongest, "p_title"] > p.loc[weakest, "p_title"]
    assert p.loc[weakest, "p_relegation"] > p.loc[strongest, "p_relegation"]


def test_completed_season_is_deterministic(league, fitted):
    df, teams, *_ = league
    full = df[df["season"] == 2022]
    table = simulate.simulate_season(fitted, full, teams, n_sims=200, seed=3)
    assert table.attrs["fixtures_remaining"] == 0
    assert set(table["p_title"].round(6)) <= {0.0, 1.0}


def test_walk_forward_beats_climatology_on_synthetic_data(league):
    df, *_ = league
    preds = backtest.walk_forward(df, season=2022, refit_days=84, half_life_days=10_000)
    assert len(preds) == 380
    table = backtest.compare(preds, df)
    assert table.loc["plpredict model", "rps"] < table.loc["climatology baseline", "rps"]
    assert table.loc["plpredict model", "log_loss"] < table.loc["climatology baseline", "log_loss"]


def test_walk_forward_never_uses_future_matches(league):
    df, *_ = league
    # Corrupt every 2022 result. If the backtest leaked any of them into training, the
    # predictions would change; they must be identical because training stops before each block.
    clean = backtest.walk_forward(df, season=2022, refit_days=120, half_life_days=10_000)
    corrupted = df.copy()
    mask = corrupted["season"] == 2022
    corrupted.loc[mask, ["home_goals", "away_goals"]] = [9, 0]
    corrupted.loc[mask, "result"] = "H"
    first_block = corrupted[mask].sort_values("date").head(1)
    leaky = backtest.walk_forward(corrupted, season=2022, refit_days=120, half_life_days=10_000)
    key = ["date", "home_team", "away_team"]
    merged = clean.merge(leaky, on=key, suffixes=("_c", "_x"))
    first_date = pd.to_datetime(first_block["date"].iloc[0])
    # First block is trained purely on 2020-21, so it must match exactly.
    early = merged[pd.to_datetime(merged["date"]) < first_date + pd.Timedelta(days=120)]
    np.testing.assert_allclose(early["p_home_c"], early["p_home_x"])


def test_compare_scores_538_on_the_same_matches(league):
    df, *_ = league
    preds = backtest.walk_forward(df, season=2022, refit_days=120, half_life_days=10_000)
    spi = preds[["season", "home_team", "away_team"]].copy()
    spi["prob1"], spi["probtie"], spi["prob2"] = preds["p_home"], preds["p_draw"], preds["p_away"]
    # A different date on the 538 side must not matter: the join uses season + teams.
    spi["date"] = pd.to_datetime(preds["date"]) + pd.Timedelta(days=1)
    table = backtest.compare(preds, df, spi)
    assert "538 SPI (archived)" in table.index
    assert table.loc["538 SPI (archived)", "rps"] == pytest.approx(table.loc["plpredict model", "rps"])
    assert table.attrs["matched_to_538"] == (len(preds), len(preds))


def test_compare_reports_partial_overlap(league):
    df, *_ = league
    preds = backtest.walk_forward(df, season=2022, refit_days=120, half_life_days=10_000)
    half = preds.head(100)
    spi = half[["season", "home_team", "away_team"]].copy()
    spi["prob1"], spi["probtie"], spi["prob2"] = half["p_home"], half["p_draw"], half["p_away"]
    table = backtest.compare(preds, df, spi)
    assert table.attrs["matched_to_538"] == (100, len(preds))
    assert table.loc["plpredict model", "n"] == 100


def test_score_metrics_perfect_and_worst_case():
    perfect = pd.DataFrame({"p_home": [1.0], "p_draw": [0.0], "p_away": [0.0], "result": ["H"]})
    wrong = pd.DataFrame({"p_home": [0.0], "p_draw": [0.0], "p_away": [1.0], "result": ["H"]})
    assert backtest.score(perfect)["brier"] == pytest.approx(0.0)
    assert backtest.score(perfect)["rps"] == pytest.approx(0.0)
    assert backtest.score(wrong)["brier"] == pytest.approx(2.0)
    assert backtest.score(wrong)["rps"] == pytest.approx(1.0)


def test_larger_ridge_shrinks_ratings_towards_average(league):
    df, *_ = league
    loose = model.fit(df, half_life_days=10_000, ridge=1e-3)
    tight = model.fit(df, half_life_days=10_000, ridge=50.0)
    assert np.std(list(tight.attack.values())) < np.std(list(loose.attack.values()))
    assert np.std(list(tight.defence.values())) < np.std(list(loose.defence.values()))


def test_early_season_mask_takes_first_n_matches_of_each_season(league):
    df, *_ = league
    preds = pd.concat(
        [
            backtest.walk_forward(df, season=s, refit_days=120, half_life_days=10_000)
            for s in (2021, 2022)
        ],
        ignore_index=True,
    )
    mask = backtest.early_season_mask(preds, n_matches=50)
    assert mask.groupby(preds["season"]).sum().to_dict() == {2021: 50, 2022: 50}
    for season, group in preds.groupby("season"):
        early_dates = pd.to_datetime(group.loc[mask[group.index], "date"])
        late_dates = pd.to_datetime(group.loc[~mask[group.index], "date"])
        assert early_dates.max() <= late_dates.min()


def test_tune_ranks_on_tune_seasons_and_reports_holdout():
    df, *_ = synthetic_league(n_seasons=4)
    table = backtest.tune(
        df,
        tune_seasons=[2021],
        holdout_seasons=[2022, 2023],
        ridges=[1e-3, 5.0],
        half_lives=[10_000.0],
        refit_days=120,
        early_matches=60,
    )
    assert len(table) == 2
    assert {"tune_rps", "holdout_rps", "tune_early_rps", "holdout_early_log_loss"} <= set(
        table.columns
    )
    assert table["tune_rps"].is_monotonic_increasing  # ranked best first
    baseline = table.attrs["climatology"]
    assert baseline["tune_rps"] > table["tune_rps"].min()  # a real model beats climatology


def test_tune_with_no_holdout_still_works():
    df, *_ = synthetic_league(n_seasons=3)
    table = backtest.tune(
        df, [2021], [], ridges=[1e-3], half_lives=[10_000.0], refit_days=120, early_matches=60
    )
    assert "holdout_rps" not in table.columns
    assert "tune_rps" in table.columns


def test_tune_reports_progress_for_every_setting():
    df, *_ = synthetic_league(n_seasons=3)
    messages: list[str] = []
    backtest.tune(
        df, [2021], [2022], ridges=[1e-3, 5.0], half_lives=[10_000.0, 365.0],
        refit_days=120, early_matches=60, progress=messages.append,
    )
    setting_lines = [m for m in messages if m.startswith("[")]
    assert [m.split("]")[0] for m in setting_lines] == ["[1/4", "[2/4", "[3/4", "[4/4"]
    assert "ridge=5" in setting_lines[2] and "half-life=365d" in setting_lines[3]
    assert all("left" in m for m in setting_lines)
    assert messages[-1].startswith("scoring the climatology")


def test_format_duration():
    assert backtest._format_duration(7) == "7s"
    assert backtest._format_duration(125) == "2m05s"
