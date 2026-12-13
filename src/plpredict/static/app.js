// Entry point. Loads data.json, then hands it to one module per tab.
// ES modules need the page to be served over http (`python -m http.server 8000 -d docs`),
// which `fetch("data.json")` already required.
import { state } from "./js/state.js";
import { initTheme, initTabs } from "./js/ui.js";
import { initDataTips } from "./js/tooltips.js";
import { renderSummary, renderTable, initTableSort } from "./js/forecast.js";
import { initFixtures } from "./js/fixtures.js";
import { initBacktest } from "./js/charts.js";
import { initTrackRecord } from "./js/track.js";

async function main() {
  initTheme();
  initTabs();
  initDataTips();
  const res = await fetch("data.json");
  state.data = await res.json();
  renderSummary();
  initTableSort();
  renderTable();
  initFixtures();
  initBacktest();
  initTrackRecord();
}

main();
