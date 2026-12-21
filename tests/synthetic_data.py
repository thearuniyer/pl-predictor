"""Synthetic leagues for tests, where the true team strengths are known."""

import numpy as np
import pandas as pd

from plpredict import storage

N_TEAMS = 20
HOME_ADV = 0.3
BASE_LOG_GOALS = 0.1
MATCHES_PER_WEEK = 10


def result_letter(home_goals: int, away_goals: int) -> str:
    if home_goals > away_goals:
        return "H"
    if home_goals < away_goals:
        return "A"
    return "D"


def match_row(season, match_number, home_team, away_team, home_goals, away_goals) -> dict:
    """One finished match, played on a weekly schedule of ten matches per matchweek."""
    season_opener = pd.Timestamp(f"{season}-08-15")
    matchweek_index = match_number // MATCHES_PER_WEEK
    return {
        "date": (season_opener + pd.Timedelta(days=7 * matchweek_index)).date(),
        "season": season,
        "home_team": home_team,
        "away_team": away_team,
        "home_goals": home_goals,
        "away_goals": away_goals,
        "result": result_letter(home_goals, away_goals),
    }


def _draw_centred_strengths(rng, scale: float = 0.3) -> np.ndarray:
    strengths = rng.normal(0, scale, N_TEAMS)
    return strengths - strengths.mean()


def _play_season(rng, season, teams, attack, defence) -> list[dict]:
    """A double round-robin in random order, with goals drawn from the true strengths."""
    pairings = [(i, j) for i in range(N_TEAMS) for j in range(N_TEAMS) if i != j]
    rows = []
    for match_number, pairing_index in enumerate(rng.permutation(len(pairings))):
        home, away = pairings[pairing_index]
        home_rate = np.exp(BASE_LOG_GOALS + attack[home] - defence[away] + HOME_ADV)
        away_rate = np.exp(BASE_LOG_GOALS + attack[away] - defence[home])
        home_goals = int(rng.poisson(home_rate))
        away_goals = int(rng.poisson(away_rate))
        rows.append(
            match_row(season, match_number, teams[home], teams[away], home_goals, away_goals)
        )
    return rows


def synthetic_league(n_seasons=3, seed=7, first_season=2020, truncate_last=None):
    """Seasons drawn from known attack/defence strengths.

    Returns (matches, team names, true attack, true defence). `truncate_last` keeps only the
    first N matches of the final season, to mimic a season still in progress.
    """
    rng = np.random.default_rng(seed)
    teams = [f"Team {i:02d}" for i in range(N_TEAMS)]
    attack = _draw_centred_strengths(rng)
    defence = _draw_centred_strengths(rng)

    rows = []
    for season_offset in range(n_seasons):
        rows += _play_season(rng, first_season + season_offset, teams, attack, defence)
    matches = pd.DataFrame(rows)

    if truncate_last is not None:
        final_season = first_season + n_seasons - 1
        earlier_seasons = matches[matches["season"] < final_season]
        partial_final_season = matches[matches["season"] == final_season].head(truncate_last)
        matches = pd.concat([earlier_seasons, partial_final_season])
    return matches.reset_index(drop=True), teams, attack, defence


PROMOTED_STRENGTH_SPREAD = 0.2
PROMOTION_HOME_ADV = 0.25
RELEGATED_PER_SEASON = 3


def _add_club(rng, strengths: dict, number: int, mean_strength: float) -> str:
    name = f"Club {number:02d}"
    attack = rng.normal(mean_strength, PROMOTED_STRENGTH_SPREAD)
    defence = rng.normal(mean_strength, PROMOTED_STRENGTH_SPREAD)
    strengths[name] = (attack, defence)
    return name


def _play_promotion_season(rng, season, clubs, strengths) -> list[dict]:
    pairings = [(home, away) for home in clubs for away in clubs if home != away]
    rows = []
    for match_number, pairing_index in enumerate(rng.permutation(len(pairings))):
        home, away = pairings[pairing_index]
        home_attack, home_defence = strengths[home]
        away_attack, away_defence = strengths[away]
        home_rate = np.exp(BASE_LOG_GOALS + home_attack - away_defence + PROMOTION_HOME_ADV)
        away_rate = np.exp(BASE_LOG_GOALS + away_attack - home_defence)
        home_goals = int(rng.poisson(home_rate))
        away_goals = int(rng.poisson(away_rate))
        rows.append(match_row(season, match_number, home, away, home_goals, away_goals))
    return rows


def promotion_league(n_seasons=7, seed=3, first_season=2010, gap=-0.35):
    """20 clubs, 3 relegated and 3 promoted each year. Promoted clubs are weaker on average.

    `gap` is how much weaker, in log goals, than a typical established club.
    """
    rng = np.random.default_rng(seed)
    strengths: dict[str, tuple[float, float]] = {}
    league = [_add_club(rng, strengths, number, mean_strength=0.0) for number in range(N_TEAMS)]
    next_club_number = N_TEAMS

    rows = []
    for season_offset in range(n_seasons):
        season = first_season + season_offset
        rows += _play_promotion_season(rng, season, league, strengths)

        overall_strength = {club: sum(strengths[club]) for club in league}
        weakest_first = sorted(league, key=overall_strength.get)
        relegated = weakest_first[:RELEGATED_PER_SEASON]
        league = [club for club in league if club not in relegated]
        for _ in range(RELEGATED_PER_SEASON):
            league.append(_add_club(rng, strengths, next_club_number, mean_strength=gap))
            next_club_number += 1
    return pd.DataFrame(rows)


def season_in_progress_database():
    """In-memory database: one finished season, then 100 matches of 2024/25 and one scheduled fixture.

    Returns (connection, team names).
    """
    matches, teams, _, _ = synthetic_league(
        n_seasons=2, seed=42, first_season=2023, truncate_last=100
    )
    connection = storage.connect(":memory:")
    storage.upsert_matches(connection, matches)

    scheduled_fixture = pd.DataFrame(
        [
            {
                "season": 2024,
                "matchweek": 15,
                "kickoff_utc": "2024-12-07T15:00:00Z",
                "date": pd.Timestamp("2024-12-07").date(),
                "home_team": teams[0],
                "away_team": teams[1],
            }
        ]
    )
    storage.replace_table(connection, "fixtures", scheduled_fixture)
    return connection, teams
