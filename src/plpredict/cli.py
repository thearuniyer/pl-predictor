"""Command-line entrypoint: `plpredict refresh`, `plpredict check`."""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import shutil
import subprocess
import sys
from collections.abc import Callable

import duckdb
import pandas as pd

from . import checks, clean, ingest, storage

MIN_TEAMS_FOR_SIMULATION = 20
MAX_PROBLEMS_SHOWN_PER_CHECK = 10
DEFAULT_HALF_LIFE_DAYS = 365.0
DEFAULT_RIDGE = 1.0
DEFAULT_SIMULATIONS = 10_000
RIDGE_HELP = "shrinkage towards an average team; larger = less trust in few matches"
SPI_FILE_HELP = (
    "  If data/raw/spi_matches.csv is a partial copy, replace it with a full copy of "
    "538's spi_matches.csv (tens of thousands of rows, including the Premier League)."
)


def current_season_start(today: dt.date | None = None) -> int:
    today = today or dt.date.today()
    season_starts_in_august = today.month >= 8
    return today.year if season_starts_in_august else today.year - 1


def _season_label(season: int) -> str:
    return f"{season}/{(season + 1) % 100:02d}"


def _known_teams(con: duckdb.DuckDBPyConnection) -> set[str]:
    return set(storage.load_matches(con)["home_team"])


def _warn_if_unmapped(label: str, cleaned: pd.DataFrame) -> None:
    unmapped = cleaned.attrs.get("unmapped_teams", [])
    if unmapped:
        print(f"{label}: teams not matched to results data: {unmapped}", file=sys.stderr)


def _progress_printer(quiet: bool) -> Callable[[str], None] | None:
    if quiet:
        return None
    return lambda line: print(line, file=sys.stderr, flush=True)


# --- refresh ---------------------------------------------------------------------------------


def _load_football_data(
    con: duckdb.DuckDBPyConnection, from_season: int, last_season: int, force: bool
) -> bool:
    """Load every season. Returns False if the current season failed, since nothing is usable."""
    for season in range(from_season, last_season + 1):
        is_current_season = season == last_season
        try:
            raw = ingest.load_footballdata_season(season, refresh=is_current_season or force)
            loaded = storage.upsert_matches(con, clean.clean_footballdata(raw, season))
            print(f"season {_season_label(season)}: {loaded} matches loaded")
        except Exception as exc:  # noqa: BLE001 - one bad season shouldn't stop the run
            print(f"season {season}: FAILED ({exc})", file=sys.stderr)
            if is_current_season:
                return False
    return True


def _load_spi_archive(con: duckdb.DuckDBPyConnection) -> None:
    try:
        spi = clean.clean_spi(ingest.load_spi_archive(), known_teams=_known_teams(con))
        loaded = storage.replace_table(con, "spi_pl", spi)
        print(
            f"spi_pl: {loaded} archived 538 Premier League forecasts loaded "
            f"(seasons {spi['season'].min()}-{spi['season'].max()})"
        )
        _warn_if_unmapped("spi_pl", spi)
    except Exception as exc:  # noqa: BLE001 - benchmark data is optional
        # Never leave a table from an earlier, different load behind: it could be wrong.
        con.execute("DROP TABLE IF EXISTS spi_pl")
        print(f"spi_pl: SKIPPED ({exc}).\n{SPI_FILE_HELP}", file=sys.stderr)


def _fetch_fpl_feed() -> tuple[list[dict], list[dict]] | None:
    """(teams, fixtures) from the FPL API, or None if the feed is down."""
    try:
        teams = ingest.load_fpl_bootstrap(refresh=True).get("teams", [])
        fixtures = ingest.load_fpl_fixtures(refresh=True)
    except Exception as exc:  # noqa: BLE001 - the FPL feed is optional
        print(f"fpl feed: SKIPPED ({exc})", file=sys.stderr)
        return None
    return teams, fixtures


def _load_fpl_results(
    con: duckdb.DuckDBPyConnection, teams: list[dict], raw_fixtures: list[dict], season: int
) -> None:
    """Fast lane: finished matches from the FPL feed, ahead of football-data.co.uk."""
    try:
        results = clean.clean_fpl_results(
            raw_fixtures, teams, season, known_teams=_known_teams(con)
        )
        storage.replace_table(con, "fpl_results", results)
        provisional = storage.merge_fpl_results(con)
        awaiting_bonus_check = sum(
            1
            for item in raw_fixtures
            if item.get("finished_provisional") and not item.get("finished")
        )
        print(
            f"fpl results: {len(results)} finished matches this season "
            f"({awaiting_bonus_check} awaiting FPL's final bonus-points check), "
            f"{provisional} not yet in football-data (provisional)"
        )
        _warn_if_unmapped("fpl results", results)
    except Exception as exc:  # noqa: BLE001 - the fast lane is optional
        print(f"fpl results: SKIPPED ({exc})", file=sys.stderr)


def _load_fixtures(
    con: duckdb.DuckDBPyConnection, teams: list[dict], raw_fixtures: list[dict], season: int
) -> None:
    try:
        fixtures = clean.clean_fpl_fixtures(
            raw_fixtures, teams, season, known_teams=_known_teams(con)
        )
        loaded = storage.replace_table(con, "fixtures", fixtures)
        print(f"fixtures: {loaded} upcoming scheduled matches loaded for {_season_label(season)}")
        _warn_if_unmapped("fixtures", fixtures)
    except Exception as exc:  # noqa: BLE001 - schedule feed is optional
        print(f"fixtures: SKIPPED ({exc})", file=sys.stderr)


def cmd_refresh(args: argparse.Namespace) -> int:
    con = storage.connect(args.db)
    last_season = current_season_start()
    if not _load_football_data(con, args.from_season, last_season, args.force):
        return 1
    if args.with_spi:
        _load_spi_archive(con)

    wants_fpl_feed = not (args.no_fixtures and args.no_fpl_results)
    fpl_feed = _fetch_fpl_feed() if wants_fpl_feed else None
    if fpl_feed is not None:
        teams, raw_fixtures = fpl_feed
        if not args.no_fpl_results:
            _load_fpl_results(con, teams, raw_fixtures, last_season)
        if not args.no_fixtures:
            _load_fixtures(con, teams, raw_fixtures, last_season)
    return cmd_check(args)


# --- check -----------------------------------------------------------------------------------


def cmd_check(args: argparse.Namespace) -> int:
    con = storage.connect(args.db)
    any_check_failed = False
    for result in checks.run_all(con):
        status = "PASS" if result.ok else "FAIL"
        print(f"[{status}] {result.name}")
        for problem in result.problems[:MAX_PROBLEMS_SHOWN_PER_CHECK]:
            print(f"    {problem}")
        any_check_failed = any_check_failed or not result.ok
    return 1 if any_check_failed else 0


# --- modelling commands ------------------------------------------------------------------------
# backtest, model and simulate are imported inside each command so that commands that do not
# fit a model (refresh, check) start quickly.


def cmd_backtest(args: argparse.Namespace) -> int:
    from . import backtest

    con = storage.connect(args.db)
    matches = storage.load_matches(con)
    predictions = backtest.walk_forward(
        matches,
        args.season,
        refit_days=args.refit_days,
        half_life_days=args.half_life,
        ridge=args.ridge,
    )
    if predictions.empty:
        print("no predictions made: not enough earlier data to train on", file=sys.stderr)
        return 1

    table = _compare_with_538_if_possible(con, predictions, matches, args.season)
    with pd.option_context("display.float_format", "{:.4f}".format):
        print(f"Season {_season_label(args.season)}, lower is better")
        print(table.to_string())
    if "matched_to_538" in table.attrs:
        matched, total = table.attrs["matched_to_538"]
        print(f"All rows scored on the {matched} of {total} predictions that have a 538 forecast.")
    return 0


def _compare_with_538_if_possible(
    con: duckdb.DuckDBPyConnection, predictions: pd.DataFrame, matches: pd.DataFrame, season: int
) -> pd.DataFrame:
    from . import backtest

    spi = storage.load_table_if_exists(con, "spi_pl")
    try:
        return backtest.compare(predictions, matches, spi)
    except ValueError as exc:
        print(f"538 comparison skipped for season {season}: {exc}", file=sys.stderr)
        return backtest.compare(predictions, matches, None)


def cmd_simulate(args: argparse.Namespace) -> int:
    from . import model, simulate

    con = storage.connect(args.db)
    matches = storage.load_matches(con)
    played = matches[matches["season"] == args.season]
    teams = sorted(set(played["home_team"]) | set(played["away_team"]))
    if len(teams) < MIN_TEAMS_FOR_SIMULATION:
        print(
            f"only {len(teams)} teams found for season {args.season}; run `refresh` first",
            file=sys.stderr,
        )
        return 1

    fitted = model.fit(matches, half_life_days=args.half_life, ridge=args.ridge)
    table = simulate.simulate_season(fitted, played, teams, n_sims=args.sims)
    for probability_column in ("p_title", "p_top4", "p_relegation"):
        table[probability_column] = (table[probability_column] * 100).round(1)

    print(
        f"{len(played)} matches played, {table.attrs['fixtures_remaining']} simulated "
        f"x {args.sims} runs (probabilities in %)"
    )
    with pd.option_context("display.max_rows", None):
        print(table.to_string(index=False))
    return 0


def parse_seasons(text: str) -> list[int]:
    """'2018-2022' -> [2018..2022]; '2018,2020' -> [2018, 2020]; '' -> []."""
    text = text.strip()
    if not text:
        return []
    if "-" in text:
        first, last = (int(part) for part in text.split("-", 1))
        return list(range(first, last + 1))
    return [int(part) for part in text.split(",")]


def _parse_floats(comma_separated: str) -> list[float]:
    return [float(part) for part in comma_separated.split(",")]


def cmd_tune(args: argparse.Namespace) -> int:
    from . import backtest

    tune_seasons = parse_seasons(args.tune_seasons)
    holdout_seasons = parse_seasons(args.holdout_seasons)
    overlapping_seasons = set(tune_seasons) & set(holdout_seasons)
    if overlapping_seasons:
        message = f"seasons cannot be in both tune and holdout: {sorted(overlapping_seasons)}"
        print(message, file=sys.stderr)
        return 1

    con = storage.connect(args.db)
    table = backtest.tune(
        storage.load_matches(con),
        tune_seasons,
        holdout_seasons,
        _parse_floats(args.ridges),
        _parse_floats(args.half_lives),
        refit_days=args.refit_days,
        early_matches=args.early_matches,
        progress=_progress_printer(args.quiet),
    )
    _print_tune_results(args, table)
    return 0


def _print_tune_results(args: argparse.Namespace, table: pd.DataFrame) -> None:
    climatology_row = pd.DataFrame([table.attrs["climatology"]])
    table_with_baseline = pd.concat([table, climatology_row], ignore_index=True)
    with pd.option_context("display.float_format", "{:.4f}".format, "display.width", 200):
        print(
            f"tune seasons {args.tune_seasons} | holdout {args.holdout_seasons or 'none'} "
            f"| 'early' = first {args.early_matches} matches of each season"
        )
        print("rows are ranked by tune_rps (lower is better); last row is the climatology baseline")
        print(table_with_baseline.to_string(index=False))

    best = table.iloc[0]
    print(
        f"\nbest on tune seasons: ridge={best['ridge']:g}, half-life={best['half_life_days']:g} days"
    )
    print(
        "check the holdout columns before adopting it: a setting that only wins on the tune "
        "seasons is overfit"
    )


def cmd_compare_priors(args: argparse.Namespace) -> int:
    from . import backtest

    con = storage.connect(args.db)
    table, priors = backtest.compare_priors(
        storage.load_matches(con),
        parse_seasons(args.seasons),
        refit_days=args.refit_days,
        half_life_days=args.half_life,
        ridge=args.ridge,
        early_matches=args.early_matches,
        n_boot=args.bootstrap,
        progress=_progress_printer(args.quiet),
    )
    with pd.option_context("display.float_format", "{:.4f}".format, "display.width", 140):
        print("\nOld rule vs promoted-club prior, same matches (lower scores are better).")
        print("diff = old minus new, so positive means the promoted prior is better.")
        print("The interval resamples whole season-weeks; if it includes 0 the gap may be noise.\n")
        print(table.to_string(index=False))
        print("\nPrior learned for each season (attack, defence; negative = weaker than average):")
        print(priors.to_string(index=False))
    return 0


# --- dashboard and run ---------------------------------------------------------------------------


def cmd_dashboard(args: argparse.Namespace) -> int:
    from . import dashboard

    con = storage.connect(args.db)
    data = dashboard.build_dashboard_data(
        con,
        season=args.season,
        n_sims=args.sims,
        half_life_days=args.half_life,
        ridge=args.ridge,
        include_backtest=not args.skip_backtest,
    )
    index_path = dashboard.render_dashboard(data, out_dir=args.out)
    print(f"dashboard written to {index_path}")
    return 0


def _ruff_command() -> list[str]:
    ruff_path = shutil.which("ruff")
    if ruff_path:
        return [ruff_path, "check", "src", "tests"]
    return [sys.executable, "-m", "ruff", "check", "src", "tests"]


def _run_tests_and_linter() -> int:
    """Return 0 if pytest and ruff both pass, otherwise the first failing exit code."""
    tests = subprocess.run([sys.executable, "-m", "pytest", "-q"], check=False)
    if tests.returncode != 0:
        return tests.returncode
    return subprocess.run(_ruff_command(), check=False).returncode


def _refresh_args(args: argparse.Namespace) -> argparse.Namespace:
    return argparse.Namespace(
        db=args.db,
        from_season=args.from_season,
        force=args.force,
        with_spi=not args.no_spi,
        no_fixtures=args.no_fixtures,
        no_fpl_results=args.no_fpl_results,
    )


def _simulate_args(args: argparse.Namespace) -> argparse.Namespace:
    return argparse.Namespace(
        db=args.db,
        season=args.season,
        sims=args.sims,
        half_life=args.half_life,
        ridge=args.ridge,
    )


def _dashboard_args(args: argparse.Namespace) -> argparse.Namespace:
    return argparse.Namespace(
        db=args.db,
        season=args.season,
        out=args.out,
        sims=args.sims,
        half_life=args.half_life,
        ridge=args.ridge,
        skip_backtest=args.skip_backtest,
    )


def cmd_run(args: argparse.Namespace) -> int:
    """Run unit tests, linter, data refresh + quality gates, simulation, and dashboard."""
    if not args.skip_checks:
        exit_code = _run_tests_and_linter()
        if exit_code != 0:
            return exit_code

    exit_code = cmd_refresh(_refresh_args(args))
    if exit_code != 0:
        return exit_code

    exit_code = cmd_simulate(_simulate_args(args))
    if exit_code != 0:
        return exit_code

    return cmd_dashboard(_dashboard_args(args))


# --- argument parsing --------------------------------------------------------------------------


def _add_half_life(parser: argparse.ArgumentParser, help_text: str | None = None) -> None:
    parser.add_argument("--half-life", type=float, default=DEFAULT_HALF_LIFE_DAYS, help=help_text)


def _add_ridge(parser: argparse.ArgumentParser, help_text: str | None = None) -> None:
    parser.add_argument("--ridge", type=float, default=DEFAULT_RIDGE, help=help_text)


def _add_season(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--season", type=int, default=current_season_start())


def _add_sims(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--sims", type=int, default=DEFAULT_SIMULATIONS)


def _add_quiet(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--quiet", action="store_true", help="do not print progress lines")


def _add_refresh_options(parser: argparse.ArgumentParser) -> None:
    """Options shared by `refresh` and `run`, which refreshes the data first."""
    parser.add_argument("--from-season", type=int, default=2016, help="first season start year")
    parser.add_argument("--force", action="store_true", help="ignore the download cache")
    parser.add_argument(
        "--no-fixtures", action="store_true", help="skip fetching upcoming FPL fixture dates"
    )
    parser.add_argument(
        "--no-fpl-results",
        action="store_true",
        help="use football-data.co.uk results only (skip the faster, provisional FPL results)",
    )


def _add_refresh_command(subcommands) -> None:
    parser = subcommands.add_parser("refresh", help="download, clean, load, then run checks")
    _add_refresh_options(parser)
    parser.add_argument("--with-spi", action="store_true", help="also load archived 538 data")
    parser.set_defaults(func=cmd_refresh)


def _add_check_command(subcommands) -> None:
    parser = subcommands.add_parser("check", help="run data-quality checks on the database")
    parser.set_defaults(func=cmd_check)


def _add_backtest_command(subcommands) -> None:
    parser = subcommands.add_parser("backtest", help="walk-forward backtest of one season")
    parser.add_argument("--season", type=int, required=True, help="season start year, e.g. 2024")
    parser.add_argument("--refit-days", type=int, default=28)
    _add_half_life(parser, "time-decay half-life, days")
    _add_ridge(parser, RIDGE_HELP)
    parser.set_defaults(func=cmd_backtest)


def _add_simulate_command(subcommands) -> None:
    parser = subcommands.add_parser("simulate", help="Monte Carlo odds for a season's final table")
    _add_season(parser)
    _add_sims(parser)
    _add_half_life(parser)
    _add_ridge(parser, RIDGE_HELP)
    parser.set_defaults(func=cmd_simulate)


def _add_tune_command(subcommands) -> None:
    parser = subcommands.add_parser(
        "tune", help="grid-search ridge and half-life with a holdout check"
    )
    parser.add_argument("--tune-seasons", default="2018-2022", help="e.g. 2018-2022 or 2018,2020")
    parser.add_argument("--holdout-seasons", default="2023-2025", help="scored, never used to rank")
    parser.add_argument("--ridges", default="0.001,0.1,1,3,10,30")
    parser.add_argument("--half-lives", default="180,365,730")
    parser.add_argument("--refit-days", type=int, default=28)
    parser.add_argument(
        "--early-matches",
        type=int,
        default=120,
        help="size of the 'early season' subset per season",
    )
    _add_quiet(parser)
    parser.set_defaults(func=cmd_tune)


def _add_compare_priors_command(subcommands) -> None:
    parser = subcommands.add_parser(
        "compare-priors", help="old promoted-club rule vs the promoted-club prior, with intervals"
    )
    parser.add_argument("--seasons", default="2018-2025", help="e.g. 2018-2025 or 2020,2022")
    _add_half_life(parser)
    _add_ridge(parser)
    parser.add_argument("--refit-days", type=int, default=28)
    parser.add_argument("--early-matches", type=int, default=120)
    parser.add_argument("--bootstrap", type=int, default=2000, help="bootstrap resamples")
    _add_quiet(parser)
    parser.set_defaults(func=cmd_compare_priors)


def _add_dashboard_command(subcommands) -> None:
    parser = subcommands.add_parser("dashboard", help="generate the static HTML/CSS/JS dashboard")
    _add_season(parser)
    parser.add_argument("--out", default="docs", help="output directory (default: docs)")
    _add_sims(parser)
    _add_half_life(parser)
    _add_ridge(parser)
    parser.add_argument("--skip-backtest", action="store_true", help="omit historical backtest")
    parser.set_defaults(func=cmd_dashboard)


def _add_run_command(subcommands) -> None:
    parser = subcommands.add_parser(
        "run", help="run checks, refresh data, simulate season, and rebuild dashboard"
    )
    _add_refresh_options(parser)
    _add_season(parser)
    parser.add_argument("--out", default="docs", help="dashboard output directory (default: docs)")
    _add_sims(parser)
    _add_half_life(parser)
    _add_ridge(parser)
    parser.add_argument("--no-spi", action="store_true", help="skip loading archived 538 data")
    parser.add_argument("--skip-checks", action="store_true", help="skip pytest and ruff")
    parser.add_argument("--skip-backtest", action="store_true", help="omit historical backtest")
    parser.set_defaults(func=cmd_run)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="plpredict")
    parser.add_argument("--db", default=None, help="DuckDB path (default: data/plpredict.duckdb)")
    parser.add_argument("-v", "--verbose", action="store_true")
    subcommands = parser.add_subparsers(dest="command", required=True)
    _add_refresh_command(subcommands)
    _add_check_command(subcommands)
    _add_backtest_command(subcommands)
    _add_simulate_command(subcommands)
    _add_tune_command(subcommands)
    _add_compare_priors_command(subcommands)
    _add_dashboard_command(subcommands)
    _add_run_command(subcommands)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
