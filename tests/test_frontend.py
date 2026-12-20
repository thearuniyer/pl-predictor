"""Browser tests for the dashboard: build the real site, serve it, drive it with Chromium.

These need the optional `browser` extra (`pip install -e ".[browser]"` then
`playwright install chromium`). Without them every test here is skipped, so a plain `pytest`
still works everywhere.
"""

import copy
import functools
import http.server
import threading
from typing import ClassVar

import pandas as pd
import pytest

from plpredict import dashboard, storage
from tests.test_model import synthetic_league

sync_api = pytest.importorskip("playwright.sync_api", reason="optional: pip install -e '.[browser]'")

TABS = ["forecast", "fixtures", "track", "backtest"]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    # Some Windows machines map .js to text/plain, which browsers refuse for ES modules.
    extensions_map: ClassVar[dict[str, str]] = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript",
    }

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """Build the real site from a synthetic league and serve it on a free local port."""
    df, teams, _, _ = synthetic_league(n_seasons=2, seed=42, first_season=2023, truncate_last=100)
    con = storage.connect(":memory:")
    storage.upsert_matches(con, df)
    storage.replace_table(
        con,
        "fixtures",
        pd.DataFrame(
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
        ),
    )
    data = dashboard.build_dashboard_data(con, season=2024, n_sims=200, include_backtest=True)
    out = tmp_path_factory.mktemp("site") / "docs"
    dashboard.render_dashboard(data, out)

    handler = functools.partial(QuietHandler, directory=str(out))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {"url": f"http://127.0.0.1:{server.server_address[1]}/index.html", "data": data, "dir": out}
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            chromium = playwright.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"Chromium is not installed (run `playwright install chromium`): {exc}")
        yield chromium
        chromium.close()


def block_third_parties(page):
    """Keep tests hermetic: the page may only talk to our local test server.

    The live site carries a third-party analytics beacon that would otherwise make real network
    calls (and CORS errors) from 127.0.0.1.
    """
    page.route(
        lambda url: not url.startswith("http://127.0.0.1"),
        lambda route: route.abort(),
    )


@pytest.fixture
def page(browser):
    page = browser.new_page()
    page.set_default_timeout(5000)  # fail fast: the page is local and small
    block_third_parties(page)
    page.errors = []
    page.on("pageerror", lambda exc: page.errors.append(str(exc)))
    # Requests we blocked on purpose show up as "Failed to load resource"; ignore only those.
    page.on(
        "console",
        lambda msg: page.errors.append(msg.text)
        if msg.type == "error" and "Failed to load resource" not in msg.text
        else None,
    )
    yield page
    page.close()


def open_site(page, site):
    page.goto(site["url"])
    page.wait_for_selector("#forecast-tbody tr")


def open_tab(page, name):
    page.click(f".tab[data-tab={name}]")
    assert "active" in page.get_attribute(f"#tab-{name}", "class")


def test_site_files_include_the_javascript_modules(site):
    modules = sorted(p.name for p in (site["dir"] / "js").glob("*.js"))
    assert {"state.js", "util.js", "forecast.js", "fixtures.js", "track.js", "charts.js"} <= set(modules)


def test_page_loads_without_errors_and_shows_every_club(page, site):
    open_site(page, site)
    assert page.locator("#forecast-tbody tr").count() == 20
    assert "Data through" in page.inner_text("#subtitle")
    assert page.inner_text("#footer-generated") == site["data"]["meta"]["generated_at"]
    assert "UTC" in page.inner_text(".site-footer")
    assert page.errors == []


def test_forecast_table_sorts_by_club_name_and_reverses(page, site):
    open_site(page, site)
    names = sorted(row["team"] for row in site["data"]["standings"])
    club_names = page.locator("#forecast-tbody .team-cell > span:not(.trend-badge)")
    page.click("#forecast-table th[data-sort=team]")
    assert club_names.all_inner_texts() == names
    page.click("#forecast-table th[data-sort=team]")
    assert club_names.all_inner_texts() == names[::-1]


def test_tabs_switch_panels(page, site):
    open_site(page, site)
    for name in TABS:
        open_tab(page, name)
        for other in TABS:
            expected = other == name
            assert ("active" in page.get_attribute(f"#tab-{other}", "class")) is expected


def test_fixtures_tab_filters_by_club_and_switches_view(page, site):
    open_site(page, site)
    open_tab(page, "fixtures")
    club = site["data"]["standings"][0]["team"]
    page.select_option("#club-filter", club)
    # The feed has a dated fixture, so the page opens on the schedule view.
    assert "Remaining Schedule" in page.inner_text("#fixtures-container")
    expected = [f for f in site["data"]["fixtures"] if club in (f["home"], f["away"])]
    assert f"{len(expected)} matches" in page.inner_text("#fixtures-container")
    page.click("#fixtures-view-pills .pill[data-view=club]")
    assert page.locator("#fixtures-container .club-card").count() == 1
    assert f"{len(expected)} remaining" in page.inner_text("#fixtures-container")


def test_track_record_lists_scored_matches_and_filters(page, site):
    open_site(page, site)
    open_tab(page, "track")
    matches = site["data"]["track_record"]["matches"]
    assert page.locator("#track-tbody tr").count() == len(matches)
    club = matches[0]["home"]
    page.select_option("#track-filter", club)
    expected = [m for m in matches if club in (m["home"], m["away"])]
    assert page.locator("#track-tbody tr").count() == len(expected)


def test_backtest_tab_draws_charts_and_switches_metric(page, site):
    open_site(page, site)
    open_tab(page, "backtest")
    assert page.locator("#bt-chart svg").count() == 1
    assert page.locator("#cal-chart svg").count() == 1
    assert page.locator("#ratings-chart circle").count() == 20
    assert page.locator("#backtest-tbody tr").count() == len(site["data"]["backtest"])
    before = page.inner_html("#backtest-tbody")
    page.click("#metric-pills .pill[data-metric=log_loss]")
    assert "active" in page.get_attribute("#metric-pills .pill[data-metric=log_loss]", "class")
    assert page.inner_html("#backtest-tbody") != before
    assert page.errors == []


def test_theme_toggle_switches_and_labels(page, site):
    open_site(page, site)
    assert page.get_attribute("html", "data-theme") == "light"
    page.click("#theme-toggle")
    assert page.get_attribute("html", "data-theme") == "dark"
    assert page.inner_text("#theme-label").lower() == "light"


def test_club_names_from_the_data_are_shown_as_text_never_run_as_html(page, site):
    evil = '<img src=x onerror="window.pwned=1">'
    data = copy.deepcopy(site["data"])
    original = data["standings"][0]["team"]

    def rename(node):
        if isinstance(node, dict):
            return {k: rename(v) for k, v in node.items()}
        if isinstance(node, list):
            return [rename(v) for v in node]
        return evil if node == original else node

    page.route("**/data.json", lambda route: route.fulfill(json=rename(data)))
    open_site(page, site)
    assert evil in page.inner_text("#forecast-tbody")  # shown literally
    for name in TABS:
        open_tab(page, name)
    circles = page.locator("#ratings-chart circle")
    for i in range(circles.count()):
        circles.nth(i).hover()
    assert page.locator("img").count() == 0
    assert page.evaluate("window.pwned") is None
    assert page.errors == []


@pytest.mark.parametrize("width", [320, 360, 390])
@pytest.mark.parametrize("tab", TABS)
def test_no_horizontal_scroll_on_phones(browser, site, width, tab):
    """Regression: the page must never be wider than the phone screen on any tab."""
    page = browser.new_page(viewport={"width": width, "height": 780}, has_touch=True, is_mobile=True)
    page.set_default_timeout(5000)
    block_third_parties(page)
    try:
        open_site(page, site)
        open_tab(page, tab)
        widths = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
        assert widths[0] <= widths[1], f"{tab} tab is {widths[0]}px wide on a {widths[1]}px screen"
    finally:
        page.close()


def test_phone_tap_targets_are_big_enough(browser, site):
    page = browser.new_page(viewport={"width": 360, "height": 780}, has_touch=True, is_mobile=True)
    page.set_default_timeout(5000)
    block_third_parties(page)
    try:
        open_site(page, site)
        small = page.evaluate(
            """() => [...document.querySelectorAll('.tab, .pill, #theme-toggle, #club-filter')]
                 .filter(e => e.offsetParent !== null)
                 .map(e => [e.className || e.id, e.getBoundingClientRect().height])
                 .filter(([, h]) => h < 40)"""
        )
        assert small == []
    finally:
        page.close()
