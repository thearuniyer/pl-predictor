"""Command-line entrypoint: `plpredict refresh`, `plpredict check`."""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import shutil
import subprocess
import sys

from . import checks, clean, ingest, storage


def current_season_start(today: dt.date | None = None) -> int:
    today = today or dt.date.today()
    return today.year if today.month >= 8 else today.year - 1


def cmd_refresh(args: argparse.Namespace) -> int:
    con = storage.connect(args.db)
    last = current_season_start()
    for year in range(args.from_season, last + 1):
        try:
            raw = ingest.load_footballdata_season(year, refresh=(year == last) or args.force)
            n = storage.upsert_matches(con, clean.clean_footballdata(raw, year))
            print(f"season {year}/{(year + 1) % 100:02d}: {n} matches loaded")
        except Exception as exc:  # noqa: BLE001 - one bad season shouldn't stop the run
            print(f"season {year}: FAILED ({exc})", file=sys.stderr)
            if year == last:
                return 1
    if args.with_spi:
        try:
            known = set(storage.load_matches(con)["home_team"])
            spi = clean.clean_spi(ingest.load_spi_archive(), known_teams=known)
            n = storage.replace_table(con, "spi_pl", spi)
            print(
                f"spi_pl: {n} archived 538 Premier League forecasts loaded "
                f"(seasons {spi['season'].min()}-{spi['season'].max()})"
            )
            unmapped = spi.attrs.get("unmapped_teams", [])
            if unmapped:
                print(f"spi_pl: teams not matched to results data: {unmapped}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - benchmark data is optional
            # Never leave a table from an earlier, different load behind: it could be wrong.
            con.execute("DROP TABLE IF EXISTS spi_pl")
            print(
                f"spi_pl: SKIPPED ({exc}).\n"
                "  If data/raw/spi_matches.csv is a partial copy, replace it with a full copy of "
                "538's spi_matches.csv (tens of thousands of rows, including the Premier League).",
                file=sys.stderr,
            )
    fpl = None
    if not (args.no_fixtures and args.no_fpl_results):
        try:
            fpl = (
                ingest.load_fpl_bootstrap(refresh=True).get("teams", []),
                ingest.load_fpl_fixtures(refresh=True),
            )
        except Exception as exc:  # noqa: BLE001 - the FPL feed is optional
            print(f"fpl feed: SKIPPED ({exc})", file=sys.stderr)
    if fpl and not args.no_fpl_results:
        _load_fpl_results(con, fpl[0], fpl[1], last)
    if fpl and not args.no_fixtures:
        try:
            known = set(storage.load_matches(con)["home_team"])
            fixtures = clean.clean_fpl_fixtures(fpl[1], fpl[0], last, known_teams=known)
            n = storage.replace_table(con, "fixtures", fixtures)
            print(f"fixtures: {n} upcoming scheduled matches loaded for {last}/{(last + 1) % 100:02d}")
            unmapped = fixtures.attrs.get("unmapped_teams", [])
            if unmapped:
                print(f"fixtures: teams not matched to results data: {unmapped}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - schedule feed is optional
            print(f"fixtures: SKIPPED ({exc})", file=sys.stderr)
    return cmd_check(args)


def _load_fpl_results(con, teams: list[dict], raw_fixtures: list[dict], season: int) -> None:
    """Fast lane: finished matches from the FPL feed, ahead of football-data.co.uk."""
    try:
        known = set(storage.load_matches(con)["home_team"])
        results = clean.clean_fpl_results(raw_fixtures, teams, season, known_teams=known)
        storage.replace_table(con, "fpl_results", results)
        provisional = storage.merge_fpl_results(con)
        awaiting = sum(
            1 for item in raw_fixtures if item.get("finished_provisional") and not item.get("finished")
        )
        print(
            f"fpl results: {len(results)} finished matches this season "
            f"({awaiting} awaiting FPL's final bonus-points check), "
            f"{provisional} not yet in football-data (provisional)"
        )
        unmapped = results.attrs.get("unmapped_teams", [])
        if unmapped:
            print(f"fpl results: teams not matched to results data: {unmapped}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - the fast lane is optional
        print(f"fpl results: SKIPPED ({exc})", file=sys.stderr)


def cmd_check(args: argparse.Namespace) -> int:
    con = storage.connect(args.db)
    failed = False
    for result in checks.run_all(con):
        status = "PASS" if result.ok else "FAIL"
        print(f"[{status}] {result.name}")
        for problem in result.problems[:10]:
            print(f"    {problem}")
        failed |= not result.ok
    return 1 if failed else 0


def cmd_backtest(args: argparse.Namespace) -> int:
    import pandas as pd

    from . import backtest

    con = storage.connect(args.db)
    matches = storage.load_matches(con)
    preds = backtest.walk_forward(
        matches,
        args.season,
        refit_days=args.refit_days,
        half_life_days=args.half_life,
        ridge=args.ridge,
    )
    if preds.empty:
        print("no predictions made: not enough earlier data to train on", file=sys.stderr)
        return 1
    spi = storage.load_table_if_exists(con, "spi_pl")
    try:
        table = backtest.compare(preds, matches, spi)
    except ValueError as exc:
        print(f"538 comparison skipped for season {args.season}: {exc}", file=sys.stderr)
        table = backtest.compare(preds, matches, None)
    with pd.option_context("display.float_format", "{:.4f}".format):
        print(f"Season {args.season}/{(args.season + 1) % 100:02d}, lower is better")
        print(table.to_string())
    if "matched_to_538" in table.attrs:
        got, total = table.attrs["matched_to_538"]
        print(f"All rows scored on the {got} of {total} predictions that have a 538 forecast.")
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    import pandas as pd

    from . import model, simulate

    con = storage.connect(args.db)
    matches = storage.load_matches(con)
    played = matches[matches["season"] == args.season]
    teams = sorted(set(played["home_team"]) | set(played["away_team"]))
    if len(teams) < 20:
        print(f"only {len(teams)} teams found for season {args.season}; run `refresh` first",
              file=sys.stderr)
        return 1
    fitted = model.fit(matches, half_life_days=args.half_life, ridge=args.ridge)
    table = simulate.simulate_season(fitted, played, teams, n_sims=args.sims)
    for col in ("p_title", "p_top4", "p_relegation"):
        table[col] = (table[col] * 100).round(1)
    print(f"{len(played)} matches played, {table.attrs['fixtures_remaining']} simulated "
          f"x {args.sims} runs (probabilities in %)")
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


def cmd_tune(args: argparse.Namespace) -> int:
    import pandas as pd

    from . import backtest

    con = storage.connect(args.db)
    matches = storage.load_matches(con)
    tune_seasons = parse_seasons(args.tune_seasons)
    holdout_seasons = parse_seasons(args.holdout_seasons)
    ridges = [float(part) for part in args.ridges.split(",")]
    half_lives = [float(part) for part in args.half_lives.split(",")]
    overlap = set(tune_seasons) & set(holdout_seasons)
    if overlap:
        print(f"seasons cannot be in both tune and holdout: {sorted(overlap)}", file=sys.stderr)
        return 1

    table = backtest.tune(
        matches,
        tune_seasons,
        holdout_seasons,
        ridges,
        half_lives,
        refit_days=args.refit_days,
        early_matches=args.early_matches,
        progress=None if args.quiet else lambda line: print(line, file=sys.stderr, flush=True),
    )
    reference = pd.DataFrame([table.attrs["climatology"]])
    full = pd.concat([table, reference], ignore_index=True)
    with pd.option_context("display.float_format", "{:.4f}".format, "display.width", 200):
        print(f"tune seasons {args.tune_seasons} | holdout {args.holdout_seasons or 'none'} "
              f"| 'early' = first {args.early_matches} matches of each season")
        print("rows are ranked by tune_rps (lower is better); last row is the climatology baseline")
        print(full.to_string(index=False))
    best = table.iloc[0]
    print(f"\nbest on tune seasons: ridge={best['ridge']:g}, half-life={best['half_life_days']:g} days")
    print("check the holdout columns before adopting it: a setting that only wins on the tune "
          "seasons is overfit")
    return 0


def cmd_compare_priors(args: argparse.Namespace) -> int:
    import pandas as pd

    from . import backtest

    con = storage.connect(args.db)
    matches = storage.load_matches(con)
    table, priors = backtest.compare_priors(
        matches,
        parse_seasons(args.seasons),
        refit_days=args.refit_days,
        half_life_days=args.half_life,
        ridge=args.ridge,
        early_matches=args.early_matches,
        n_boot=args.bootstrap,
        progress=None if args.quiet else lambda msg: print(msg, file=sys.stderr, flush=True),
    )
    with pd.option_context("display.float_format", "{:.4f}".format, "display.width", 140):
        print("\nOld rule vs promoted-club prior, same matches (lower scores are better).")
        print("diff = old minus new, so positive means the promoted prior is better.")
        print("The interval resamples whole season-weeks; if it includes 0 the gap may be noise.\n")
        print(table.to_string(index=False))
        print("\nPrior learned for each season (attack, defence; negative = weaker than average):")
        print(priors.to_string(index=False))
    return 0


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


def cmd_run(args: argparse.Namespace) -> int:
    """Run unit tests, linter, data refresh + quality gates, simulation, and dashboard."""
    if not args.skip_checks:
        for cmd in ([sys.executable, "-m", "pytest", "-q"],):
            res = subprocess.run(cmd, check=False)
            if res.returncode != 0:
                return res.returncode
        ruff_bin = shutil.which("ruff")
        ruff_cmd = [ruff_bin, "check", "src", "tests"] if ruff_bin else [
            sys.executable, "-m", "ruff", "check", "src", "tests"
        ]
        res = subprocess.run(ruff_cmd, check=False)
        if res.returncode != 0:
            return res.returncode

    refresh_args = argparse.Namespace(
        db=args.db,
        from_season=args.from_season,
        force=args.force,
        with_spi=not args.no_spi,
        no_fixtures=args.no_fixtures,
        no_fpl_results=args.no_fpl_results,
    )
    rc = cmd_refresh(refresh_args)
    if rc != 0:
        return rc

    sim_args = argparse.Namespace(
        db=args.db,
        season=args.season,
        sims=args.sims,
        half_life=args.half_life,
        ridge=args.ridge,
    )
    rc = cmd_simulate(sim_args)
    if rc != 0:
        return rc

    dash_args = argparse.Namespace(
        db=args.db,
        season=args.season,
        out=args.out,
        sims=args.sims,
        half_life=args.half_life,
        ridge=args.ridge,
        skip_backtest=args.skip_backtest,
    )
    return cmd_dashboard(dash_args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="plpredict")
    parser.add_argument("--db", default=None, help="DuckDB path (default: data/plpredict.duckdb)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p_refresh = sub.add_parser("refresh", help="download, clean, load, then run checks")
    p_refresh.add_argument("--from-season", type=int, default=2016, help="first season start year")
    p_refresh.add_argument("--force", action="store_true", help="ignore the download cache")
    p_refresh.add_argument("--with-spi", action="store_true", help="also load archived 538 data")
    p_refresh.add_argument(
        "--no-fixtures", action="store_true", help="skip fetching upcoming FPL fixture dates"
    )
    p_refresh.add_argument(
        "--no-fpl-results", action="store_true",
        help="use football-data.co.uk results only (skip the faster, provisional FPL results)",
    )
    p_refresh.set_defaults(func=cmd_refresh)

    p_check = sub.add_parser("check", help="run data-quality checks on the database")
    p_check.set_defaults(func=cmd_check)

    p_bt = sub.add_parser("backtest", help="walk-forward backtest of one season")
    p_bt.add_argument("--season", type=int, required=True, help="season start year, e.g. 2024")
    p_bt.add_argument("--refit-days", type=int, default=28)
    p_bt.add_argument("--half-life", type=float, default=365.0, help="time-decay half-life, days")
    p_bt.add_argument("--ridge", type=float, default=1.0,
                      help="shrinkage towards an average team; larger = less trust in few matches")
    p_bt.set_defaults(func=cmd_backtest)

    p_sim = sub.add_parser("simulate", help="Monte Carlo odds for a season's final table")
    p_sim.add_argument("--season", type=int, default=current_season_start())
    p_sim.add_argument("--sims", type=int, default=10_000)
    p_sim.add_argument("--half-life", type=float, default=365.0)
    p_sim.add_argument("--ridge", type=float, default=1.0,
                       help="shrinkage towards an average team; larger = less trust in few matches")
    p_sim.set_defaults(func=cmd_simulate)

    p_tune = sub.add_parser("tune", help="grid-search ridge and half-life with a holdout check")
    p_tune.add_argument("--tune-seasons", default="2018-2022", help="e.g. 2018-2022 or 2018,2020")
    p_tune.add_argument("--holdout-seasons", default="2023-2025", help="scored, never used to rank")
    p_tune.add_argument("--ridges", default="0.001,0.1,1,3,10,30")
    p_tune.add_argument("--half-lives", default="180,365,730")
    p_tune.add_argument("--refit-days", type=int, default=28)
    p_tune.add_argument("--early-matches", type=int, default=120,
                        help="size of the 'early season' subset per season")
    p_tune.add_argument("--quiet", action="store_true", help="do not print progress lines")
    p_tune.set_defaults(func=cmd_tune)

    p_cmp = sub.add_parser(
        "compare-priors", help="old promoted-club rule vs the promoted-club prior, with intervals"
    )
    p_cmp.add_argument("--seasons", default="2018-2025", help="e.g. 2018-2025 or 2020,2022")
    p_cmp.add_argument("--half-life", type=float, default=365.0)
    p_cmp.add_argument("--ridge", type=float, default=1.0)
    p_cmp.add_argument("--refit-days", type=int, default=28)
    p_cmp.add_argument("--early-matches", type=int, default=120)
    p_cmp.add_argument("--bootstrap", type=int, default=2000, help="bootstrap resamples")
    p_cmp.add_argument("--quiet", action="store_true", help="do not print progress lines")
    p_cmp.set_defaults(func=cmd_compare_priors)

    p_dash = sub.add_parser("dashboard", help="generate the static HTML/CSS/JS dashboard")
    p_dash.add_argument("--season", type=int, default=current_season_start())
    p_dash.add_argument("--out", default="docs", help="output directory (default: docs)")
    p_dash.add_argument("--sims", type=int, default=10_000)
    p_dash.add_argument("--half-life", type=float, default=365.0)
    p_dash.add_argument("--ridge", type=float, default=1.0)
    p_dash.add_argument("--skip-backtest", action="store_true", help="omit historical backtest")
    p_dash.set_defaults(func=cmd_dashboard)

    p_run = sub.add_parser(
        "run", help="run checks, refresh data, simulate season, and rebuild dashboard"
    )
    p_run.add_argument("--from-season", type=int, default=2016, help="first season start year")
    p_run.add_argument("--season", type=int, default=current_season_start())
    p_run.add_argument("--out", default="docs", help="dashboard output directory (default: docs)")
    p_run.add_argument("--sims", type=int, default=10_000)
    p_run.add_argument("--half-life", type=float, default=365.0)
    p_run.add_argument("--ridge", type=float, default=1.0)
    p_run.add_argument("--force", action="store_true", help="ignore the download cache")
    p_run.add_argument("--no-spi", action="store_true", help="skip loading archived 538 data")
    p_run.add_argument(
        "--no-fixtures", action="store_true", help="skip fetching upcoming FPL fixture dates"
    )
    p_run.add_argument(
        "--no-fpl-results", action="store_true",
        help="use football-data.co.uk results only (skip the faster, provisional FPL results)",
    )
    p_run.add_argument("--skip-checks", action="store_true", help="skip pytest and ruff")
    p_run.add_argument("--skip-backtest", action="store_true", help="omit historical backtest")
    p_run.set_defaults(func=cmd_run)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
