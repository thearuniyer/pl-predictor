"""Model tests on synthetic leagues, where the true team strengths are known."""

import numpy as np
import pandas as pd
import pytest

from plpredict import backtest, model, simulate
from tests.synthetic_data import promotion_league, synthetic_league

NO_DECAY_HALF_LIFE = (
    10_000  # data from a synthetic league is stationary, so older matches count fully
)
MATCH_KEY = ["date", "home_team", "away_team"]


def predictions_for_2022(matches, refit_days=120):
    return backtest.walk_forward(
        matches, season=2022, refit_days=refit_days, half_life_days=NO_DECAY_HALF_LIFE
    )


def overall_strength(attack, defence):
    return attack + defence


def with_538_columns(predictions):
    """The model's own probabilities in the column layout of the archived 538 file."""
    forecasts = predictions[["season", "home_team", "away_team"]].copy()
    forecasts["prob1"] = predictions["p_home"]
    forecasts["probtie"] = predictions["p_draw"]
    forecasts["prob2"] = predictions["p_away"]
    return forecasts


@pytest.fixture(scope="module")
def league():
    return synthetic_league()


@pytest.fixture(scope="module")
def fitted(league):
    matches, *_ = league
    return model.fit(matches, half_life_days=NO_DECAY_HALF_LIFE)


# --- fitting ---------------------------------------------------------------------------------


def test_fit_recovers_true_strengths(league, fitted):
    _, teams, true_attack, true_defence = league
    fitted_attack = np.array([fitted.attack[team] for team in teams])
    fitted_defence = np.array([fitted.defence[team] for team in teams])
    assert np.corrcoef(fitted_attack, true_attack)[0, 1] > 0.75
    assert np.corrcoef(fitted_defence, true_defence)[0, 1] > 0.75


def test_fit_recovers_home_advantage(fitted):
    assert 0.15 < fitted.home_adv < 0.45


def test_ratings_are_centred(fitted):
    assert abs(np.mean(list(fitted.attack.values()))) < 1e-9
    assert abs(np.mean(list(fitted.defence.values()))) < 1e-9


def test_score_matrix_is_a_distribution(fitted):
    score_matrix = fitted.score_matrix("Team 00", "Team 01")
    assert score_matrix.min() >= 0
    assert score_matrix.sum() == pytest.approx(1.0)


def test_outcome_probs_sum_to_one_and_favour_the_stronger_side(league, fitted):
    _, teams, true_attack, true_defence = league
    strength = overall_strength(true_attack, true_defence)
    strongest, weakest = teams[int(strength.argmax())], teams[int(strength.argmin())]

    p_home, p_draw, p_away = fitted.outcome_probs(strongest, weakest)
    assert p_home + p_draw + p_away == pytest.approx(1.0)
    assert p_home > p_away

    reverse_p_home, _, reverse_p_away = fitted.outcome_probs(weakest, strongest)
    # Home advantage helps the weak side, but not enough to flip a big gap in strength.
    assert reverse_p_away > reverse_p_home - 0.2


def test_unknown_team_gets_default_rating(fitted):
    p_home, p_draw, p_away = fitted.outcome_probs("Promoted FC", "Team 00")
    assert p_home + p_draw + p_away == pytest.approx(1.0)


def test_fit_ignores_matches_on_or_after_as_of(league):
    matches, *_ = league
    cutoff = pd.Timestamp("2021-08-15")
    fitted = model.fit(matches, as_of=cutoff)
    assert fitted.n_matches == (pd.to_datetime(matches["date"]) < cutoff).sum()


def test_fit_needs_enough_data():
    no_matches = pd.DataFrame(
        columns=["date", "home_team", "away_team", "home_goals", "away_goals"]
    )
    with pytest.raises(ValueError):
        model.fit(no_matches)


def test_larger_ridge_shrinks_ratings_towards_average(league):
    matches, *_ = league
    loose = model.fit(matches, half_life_days=NO_DECAY_HALF_LIFE, ridge=1e-3)
    tight = model.fit(matches, half_life_days=NO_DECAY_HALF_LIFE, ridge=50.0)
    assert np.std(list(tight.attack.values())) < np.std(list(loose.attack.values()))
    assert np.std(list(tight.defence.values())) < np.std(list(loose.defence.values()))


# --- season simulation -------------------------------------------------------------------------


def test_simulation_probabilities_are_consistent(league, fitted):
    matches, teams, *_ = league
    played = matches[matches["season"] == 2022].head(190)
    table = simulate.simulate_season(fitted, played, teams, n_sims=2000, seed=1)
    assert table["p_title"].sum() == pytest.approx(1.0)
    assert table["p_top4"].sum() == pytest.approx(4.0)
    assert table["p_relegation"].sum() == pytest.approx(3.0)
    assert table.attrs["fixtures_remaining"] == 380 - 190


def test_stronger_teams_win_the_title_more_often(league, fitted):
    matches, teams, true_attack, true_defence = league
    no_matches_played = matches.iloc[0:0]
    table = simulate.simulate_season(fitted, no_matches_played, teams, n_sims=3000, seed=2)

    strength = overall_strength(true_attack, true_defence)
    strongest, weakest = teams[int(strength.argmax())], teams[int(strength.argmin())]
    odds = table.set_index("team")
    assert odds.loc[strongest, "p_title"] > odds.loc[weakest, "p_title"]
    assert odds.loc[weakest, "p_relegation"] > odds.loc[strongest, "p_relegation"]


def test_completed_season_is_deterministic(league, fitted):
    matches, teams, *_ = league
    finished_season = matches[matches["season"] == 2022]
    table = simulate.simulate_season(fitted, finished_season, teams, n_sims=200, seed=3)
    assert table.attrs["fixtures_remaining"] == 0
    assert set(table["p_title"].round(6)) <= {0.0, 1.0}


# --- backtesting -------------------------------------------------------------------------------


def test_walk_forward_beats_climatology_on_synthetic_data(league):
    matches, *_ = league
    predictions = predictions_for_2022(matches, refit_days=84)
    assert len(predictions) == 380

    scores = backtest.compare(predictions, matches)
    model_scores = scores.loc["plpredict model"]
    climatology_scores = scores.loc["climatology baseline"]
    assert model_scores["rps"] < climatology_scores["rps"]
    assert model_scores["log_loss"] < climatology_scores["log_loss"]


def test_walk_forward_never_uses_future_matches(league):
    matches, *_ = league
    honest = predictions_for_2022(matches)

    # Make every 2022 result a 9-0 home win. If any leaked into training, predictions for the
    # first block would change. They must not: that block is trained on 2020-21 alone.
    in_2022 = matches["season"] == 2022
    corrupted = matches.copy()
    corrupted.loc[in_2022, ["home_goals", "away_goals"]] = [9, 0]
    corrupted.loc[in_2022, "result"] = "H"
    from_corrupted_data = predictions_for_2022(corrupted)

    both = honest.merge(from_corrupted_data, on=MATCH_KEY, suffixes=("_honest", "_corrupted"))
    first_match_date = pd.to_datetime(matches[in_2022]["date"]).min()
    first_block_end = first_match_date + pd.Timedelta(days=120)
    first_block = both[pd.to_datetime(both["date"]) < first_block_end]
    np.testing.assert_allclose(first_block["p_home_honest"], first_block["p_home_corrupted"])


def test_compare_scores_538_on_the_same_matches(league):
    matches, *_ = league
    predictions = predictions_for_2022(matches)
    forecasts_538 = with_538_columns(predictions)
    # A different date on the 538 side must not matter: the join uses season + teams.
    forecasts_538["date"] = pd.to_datetime(predictions["date"]) + pd.Timedelta(days=1)

    table = backtest.compare(predictions, matches, forecasts_538)
    assert "538 SPI (archived)" in table.index
    assert table.loc["538 SPI (archived)", "rps"] == pytest.approx(
        table.loc["plpredict model", "rps"]
    )
    assert table.attrs["matched_to_538"] == (len(predictions), len(predictions))


def test_compare_reports_partial_overlap(league):
    matches, *_ = league
    predictions = predictions_for_2022(matches)
    forecasts_for_first_100 = with_538_columns(predictions.head(100))

    table = backtest.compare(predictions, matches, forecasts_for_first_100)
    assert table.attrs["matched_to_538"] == (100, len(predictions))
    assert table.loc["plpredict model", "n"] == 100


def test_score_metrics_perfect_and_worst_case():
    perfect = pd.DataFrame({"p_home": [1.0], "p_draw": [0.0], "p_away": [0.0], "result": ["H"]})
    worst = pd.DataFrame({"p_home": [0.0], "p_draw": [0.0], "p_away": [1.0], "result": ["H"]})
    assert backtest.score(perfect)["brier"] == pytest.approx(0.0)
    assert backtest.score(perfect)["rps"] == pytest.approx(0.0)
    assert backtest.score(worst)["brier"] == pytest.approx(2.0)
    assert backtest.score(worst)["rps"] == pytest.approx(1.0)


def test_early_season_mask_takes_first_n_matches_of_each_season(league):
    matches, *_ = league
    predictions = pd.concat(
        [
            backtest.walk_forward(
                matches, season=season, refit_days=120, half_life_days=NO_DECAY_HALF_LIFE
            )
            for season in (2021, 2022)
        ],
        ignore_index=True,
    )
    is_early = backtest.early_season_mask(predictions, n_matches=50)
    assert is_early.groupby(predictions["season"]).sum().to_dict() == {2021: 50, 2022: 50}

    for _, season_predictions in predictions.groupby("season"):
        early_dates = pd.to_datetime(
            season_predictions.loc[is_early[season_predictions.index], "date"]
        )
        late_dates = pd.to_datetime(
            season_predictions.loc[~is_early[season_predictions.index], "date"]
        )
        assert early_dates.max() <= late_dates.min()


# --- tuning ----------------------------------------------------------------------------------

TUNE_SETTINGS = {"refit_days": 120, "early_matches": 60}


def test_tune_ranks_on_tune_seasons_and_reports_holdout():
    matches, *_ = synthetic_league(n_seasons=4)
    table = backtest.tune(
        matches,
        tune_seasons=[2021],
        holdout_seasons=[2022, 2023],
        ridges=[1e-3, 5.0],
        half_lives=[10_000.0],
        **TUNE_SETTINGS,
    )
    assert len(table) == 2
    expected_columns = {"tune_rps", "holdout_rps", "tune_early_rps", "holdout_early_log_loss"}
    assert expected_columns <= set(table.columns)
    assert table["tune_rps"].is_monotonic_increasing  # ranked best first

    climatology = table.attrs["climatology"]
    assert climatology["tune_rps"] > table["tune_rps"].min()  # a real model beats climatology


def test_tune_with_no_holdout_still_works():
    matches, *_ = synthetic_league(n_seasons=3)
    table = backtest.tune(
        matches, [2021], [], ridges=[1e-3], half_lives=[10_000.0], **TUNE_SETTINGS
    )
    assert "holdout_rps" not in table.columns
    assert "tune_rps" in table.columns


def test_tune_reports_progress_for_every_setting():
    matches, *_ = synthetic_league(n_seasons=3)
    messages: list[str] = []
    backtest.tune(
        matches,
        [2021],
        [2022],
        ridges=[1e-3, 5.0],
        half_lives=[10_000.0, 365.0],
        progress=messages.append,
        **TUNE_SETTINGS,
    )
    setting_lines = [message for message in messages if message.startswith("[")]
    counters = [line.split("]")[0] for line in setting_lines]
    assert counters == ["[1/4", "[2/4", "[3/4", "[4/4"]
    assert "ridge=5" in setting_lines[2]
    assert "half-life=365d" in setting_lines[3]
    assert all("left" in line for line in setting_lines)
    assert messages[-1].startswith("scoring the climatology")


def test_format_duration():
    assert backtest._format_duration(7) == "7s"
    assert backtest._format_duration(125) == "2m05s"


# --- promoted-club prior ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def promo_world():
    return promotion_league()


def test_promoted_clubs_are_those_absent_the_season_before(promo_world):
    promoted = model.promoted_clubs(promo_world, 2012)
    assert len(promoted) == 3
    previous_season = promo_world[promo_world["season"] == 2011]
    assert promoted.isdisjoint(set(previous_season["home_team"]))


def test_nobody_is_promoted_in_the_first_season_of_the_data(promo_world):
    assert model.promoted_clubs(promo_world, 2010) == set()


def test_fixture_list_can_name_promoted_clubs_before_they_have_played(promo_world):
    promoted = model.promoted_clubs(promo_world, 2012, extra_teams=["Newbie FC"])
    assert "Newbie FC" in promoted


def test_prior_needs_several_promoted_clubs_seen_before_it_is_used(promo_world):
    history = model.first_season_ratings(promo_world)
    assert model.promoted_prior_for(2011, history) is None


def test_prior_reflects_that_promoted_clubs_are_weaker(promo_world):
    history = model.first_season_ratings(promo_world)
    attack, defence = model.promoted_prior_for(2015, history)
    assert attack < 0
    assert defence < 0


def test_prior_is_learned_from_earlier_seasons_only(promo_world):
    prior_for_2015 = model.promoted_prior_for(2015, model.first_season_ratings(promo_world))

    # Swap home and away goals from 2015 onward. The 2015 prior must not notice.
    changed = promo_world.copy()
    from_2015 = changed["season"] >= 2015
    swapped_goals = changed.loc[from_2015, ["away_goals", "home_goals"]].to_numpy()
    changed.loc[from_2015, ["home_goals", "away_goals"]] = swapped_goals

    prior_after_change = model.promoted_prior_for(2015, model.first_season_ratings(changed))
    assert prior_after_change == pytest.approx(prior_for_2015)


def test_club_with_no_games_starts_exactly_at_the_prior(promo_world):
    training = promo_world[promo_world["season"] < 2014]
    fitted = model.fit(training, promoted=["Not Yet Seen"], promoted_prior=(-0.3, -0.25))
    assert (fitted.default_attack, fitted.default_defence) == (-0.3, -0.25)


def test_legacy_rule_is_untouched_when_no_prior_is_given(promo_world):
    training = promo_world[promo_world["season"] < 2014]
    legacy = model.fit(training)
    assert legacy.default_attack != -0.3


def test_promoted_club_is_pulled_toward_the_prior_not_toward_zero(promo_world):
    season = 2014
    promoted = model.promoted_clubs(promo_world, season)
    club = min(promoted)

    dates = pd.to_datetime(promo_world["date"])
    is_earlier_season = promo_world["season"] < season
    is_first_weeks_of_season = (promo_world["season"] == season) & (
        dates < pd.Timestamp(f"{season}-09-20")
    )
    early_in_season = promo_world[is_earlier_season | is_first_weeks_of_season]

    weak_prior = (-0.5, -0.5)
    with_prior = model.fit(early_in_season, promoted=promoted, promoted_prior=weak_prior, ridge=5.0)
    without_prior = model.fit(early_in_season, ridge=5.0)

    rating_with_prior = with_prior.attack[club] + with_prior.defence[club]
    rating_without_prior = without_prior.attack[club] + without_prior.defence[club]
    assert rating_with_prior < rating_without_prior


def test_promoted_prior_forecasts_do_not_use_future_matches(promo_world):
    cutoff = pd.Timestamp("2015-12-01")
    honest = backtest.walk_forward(promo_world, 2015, refit_days=120, promoted_prior=True)

    dates = pd.to_datetime(promo_world["date"])
    is_after_cutoff = (promo_world["season"] == 2015) & (dates >= cutoff)
    corrupted = promo_world.copy()
    corrupted.loc[is_after_cutoff, ["home_goals", "away_goals"]] = [9, 0]
    corrupted.loc[is_after_cutoff, "result"] = "H"
    from_corrupted_data = backtest.walk_forward(
        corrupted, 2015, refit_days=120, promoted_prior=True
    )

    def before_cutoff(predictions):
        is_before_cutoff = pd.to_datetime(predictions["date"]) < cutoff
        return predictions[is_before_cutoff].reset_index(drop=True)

    pd.testing.assert_frame_equal(before_cutoff(honest), before_cutoff(from_corrupted_data))


def test_compare_priors_reports_paired_slices_with_consistent_intervals(promo_world):
    table, priors = backtest.compare_priors(promo_world, [2015], refit_days=56, n_boot=200)
    expected_slices = {"all matches", "involving a promoted club", "no promoted club"}
    assert expected_slices <= set(table["slice"])
    assert set(table["metric"]) == {"rps", "log_loss"}
    assert (table["ci_low"] <= table["diff"]).all()
    assert (table["diff"] <= table["ci_high"]).all()
    assert priors.loc[0, "season"] == 2015
    assert priors.loc[0, "prior_attack"] < 0


def test_prior_does_not_hurt_where_promoted_clubs_really_are_weak(promo_world):
    table, _ = backtest.compare_priors(promo_world, [2015], refit_days=56, n_boot=200)
    is_promoted_rps = (table["slice"] == "involving a promoted club") & (table["metric"] == "rps")
    # diff = old rule minus new rule, so a large negative number would mean the prior hurts.
    assert table[is_promoted_rps]["diff"].iloc[0] > -0.002
