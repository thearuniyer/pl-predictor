"""Browser tests for the dashboard: build the real site, serve it, drive it with Chromium.

These need the optional `browser` extra (`pip install -e ".[browser]"` then
`playwright install chromium`). Without them every test here is skipped, so a plain `pytest`
still works everywhere.
"""

import contextlib
import copy
import functools
import http.server
import threading
from typing import ClassVar

import pytest

from plpredict import dashboard
from tests.synthetic_data import season_in_progress_database

sync_api = pytest.importorskip(
    "playwright.sync_api", reason="optional: pip install -e '.[browser]'"
)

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
    connection, _ = season_in_progress_database()
    data = dashboard.build_dashboard_data(
        connection, season=2024, n_sims=200, include_backtest=True
    )
    site_dir = tmp_path_factory.mktemp("site") / "docs"
    dashboard.render_dashboard(data, site_dir)

    handler = functools.partial(QuietHandler, directory=str(site_dir))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    yield {"url": f"http://127.0.0.1:{port}/index.html", "data": data, "dir": site_dir}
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

    def record_console_error(message):
        # Requests we blocked on purpose show up as "Failed to load resource"; ignore only those.
        is_error = message.type == "error"
        is_blocked_request = "Failed to load resource" in message.text
        if is_error and not is_blocked_request:
            page.errors.append(message.text)

    page.on("pageerror", lambda exc: page.errors.append(str(exc)))
    page.on("console", record_console_error)
    yield page
    page.close()


@contextlib.contextmanager
def phone_page(browser, width):
    """A touch-screen phone browser tab of the given width."""
    page = browser.new_page(
        viewport={"width": width, "height": 780}, has_touch=True, is_mobile=True
    )
    page.set_default_timeout(5000)
    block_third_parties(page)
    try:
        yield page
    finally:
        page.close()


def open_site(page, site):
    page.goto(site["url"])
    page.wait_for_selector("#forecast-tbody tr")


def open_tab(page, name):
    page.click(f".tab[data-tab={name}]")
    assert "active" in page.get_attribute(f"#tab-{name}", "class")


def test_site_files_include_the_javascript_modules(site):
    published = {path.name for path in (site["dir"] / "js").glob("*.js")}
    expected = {"state.js", "util.js", "forecast.js", "fixtures.js", "track.js", "charts.js"}
    assert expected <= published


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
    for selected_tab in TABS:
        open_tab(page, selected_tab)
        for tab in TABS:
            is_active = "active" in page.get_attribute(f"#tab-{tab}", "class")
            assert is_active == (tab == selected_tab)


def test_fixtures_tab_filters_by_club_and_switches_view(page, site):
    open_site(page, site)
    open_tab(page, "fixtures")
    club = site["data"]["standings"][0]["team"]
    page.select_option("#club-filter", club)
    # The feed has a dated fixture, so the page opens on the schedule view.
    assert "Remaining Schedule" in page.inner_text("#fixtures-container")
    club_fixtures = [
        fixture
        for fixture in site["data"]["fixtures"]
        if club in (fixture["home"], fixture["away"])
    ]
    assert f"{len(club_fixtures)} matches" in page.inner_text("#fixtures-container")

    page.click("#fixtures-view-pills .pill[data-view=club]")
    assert page.locator("#fixtures-container .club-card").count() == 1
    assert f"{len(club_fixtures)} remaining" in page.inner_text("#fixtures-container")


def test_track_record_lists_scored_matches_and_filters(page, site):
    open_site(page, site)
    open_tab(page, "track")
    matches = site["data"]["track_record"]["matches"]
    assert page.locator("#track-tbody tr").count() == len(matches)
    club = matches[0]["home"]
    page.select_option("#track-filter", club)
    club_matches = [match for match in matches if club in (match["home"], match["away"])]
    assert page.locator("#track-tbody tr").count() == len(club_matches)


def test_backtest_tab_draws_charts_and_switches_metric(page, site):
    open_site(page, site)
    open_tab(page, "backtest")
    assert page.locator("#bt-chart svg").count() == 1
    assert page.locator("#cal-chart svg").count() == 1
    assert page.locator("#ratings-chart circle").count() == 20
    assert page.locator("#backtest-tbody tr").count() == len(site["data"]["backtest"])
    table_before = page.inner_html("#backtest-tbody")
    log_loss_pill = "#metric-pills .pill[data-metric=log_loss]"
    page.click(log_loss_pill)
    assert "active" in page.get_attribute(log_loss_pill, "class")
    assert page.inner_html("#backtest-tbody") != table_before
    assert page.errors == []


def test_theme_toggle_switches_and_labels(page, site):
    open_site(page, site)
    assert page.get_attribute("html", "data-theme") == "light"
    page.click("#theme-toggle")
    assert page.get_attribute("html", "data-theme") == "dark"
    assert page.inner_text("#theme-label").lower() == "light"


def test_club_names_from_the_data_are_shown_as_text_never_run_as_html(page, site):
    malicious_name = '<img src=x onerror="window.pwned=1">'
    data = copy.deepcopy(site["data"])
    original_name = data["standings"][0]["team"]

    def replace_club_name(node):
        if isinstance(node, dict):
            return {key: replace_club_name(value) for key, value in node.items()}
        if isinstance(node, list):
            return [replace_club_name(item) for item in node]
        if node == original_name:
            return malicious_name
        return node

    page.route("**/data.json", lambda route: route.fulfill(json=replace_club_name(data)))
    open_site(page, site)
    assert malicious_name in page.inner_text("#forecast-tbody")  # shown literally
    for tab in TABS:
        open_tab(page, tab)
    circles = page.locator("#ratings-chart circle")
    for index in range(circles.count()):
        circles.nth(index).hover()
    assert page.locator("img").count() == 0
    assert page.evaluate("window.pwned") is None
    assert page.errors == []


@pytest.mark.parametrize("width", [320, 360, 390])
@pytest.mark.parametrize("tab", TABS)
def test_no_horizontal_scroll_on_phones(browser, site, width, tab):
    """Regression: the page must never be wider than the phone screen on any tab."""
    with phone_page(browser, width) as page:
        open_site(page, site)
        open_tab(page, tab)
        page_width, screen_width = page.evaluate(
            "[document.documentElement.scrollWidth, window.innerWidth]"
        )
        assert page_width <= screen_width, (
            f"{tab} tab is {page_width}px wide on a {screen_width}px screen"
        )


MIN_TAP_TARGET_HEIGHT_PX = 40
LIST_TAP_TARGETS_THAT_ARE_TOO_SHORT = """(minHeight) =>
    [...document.querySelectorAll('.tab, .pill, #theme-toggle, #club-filter')]
        .filter(element => element.offsetParent !== null)
        .map(element => [element.className || element.id, element.getBoundingClientRect().height])
        .filter(([, height]) => height < minHeight)"""


def test_phone_tap_targets_are_big_enough(browser, site):
    with phone_page(browser, width=360) as page:
        open_site(page, site)
        too_short = page.evaluate(LIST_TAP_TARGETS_THAT_ARE_TOO_SHORT, MIN_TAP_TARGET_HEIGHT_PX)
        assert too_short == []


def test_phone_bottom_bar_is_pinned_and_switches_tabs(browser, site):
    with phone_page(browser, width=360) as page:
        open_site(page, site)
        bar = page.evaluate(
            """() => {
                const rect = document.querySelector('.tabs-bar').getBoundingClientRect();
                return {bottom: rect.bottom, height: window.innerHeight,
                        position: getComputedStyle(document.querySelector('.tabs-bar')).position};
            }"""
        )
        assert bar["position"] == "fixed"
        assert abs(bar["bottom"] - bar["height"]) < 1
        open_tab(page, "track")
        assert page.locator(".tab.active .tab-label-short").is_visible()


def test_phone_track_record_shows_match_cards_and_edge_chart(browser, site):
    matches = site["data"]["track_record"]["matches"]
    with phone_page(browser, width=360) as page:
        open_site(page, site)
        open_tab(page, "track")
        assert page.locator("#track-cards .match-card").count() == min(len(matches), 30)
        assert page.locator("#skill-card").is_visible()
        assert page.locator("#skill-chart svg").count() == 1
        assert page.locator("#track-table-wrap").is_hidden()


def test_phone_backtest_shows_season_list_and_fitted_charts(browser, site):
    with phone_page(browser, width=360) as page:
        open_site(page, site)
        open_tab(page, "backtest")
        seasons = site["data"]["backtest"]
        assert page.locator("#backtest-list .season-row").count() == len(seasons)
        for chart in ("#bt-chart", "#cal-chart", "#ratings-chart"):
            fits = page.evaluate(
                "selector => { const svg = document.querySelector(selector + ' svg');"
                " return svg.getBoundingClientRect().width <= document.documentElement.clientWidth; }",
                chart,
            )
            assert fits
