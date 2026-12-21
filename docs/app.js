// Entry point. Loads data.json, then hands it to one module per tab.
// ES modules need the page to be served over http (`python -m http.server 8000 -d docs`),
// which `fetch("data.json")` already required.
import { state } from "./js/state.js?v=19c9088278";
import { initTheme, initTabs } from "./js/ui.js?v=19c9088278";
import { initDataTips } from "./js/tooltips.js?v=19c9088278";
import { renderSummary, renderTable, initTableSort } from "./js/forecast.js?v=19c9088278";
import { initFixtures } from "./js/fixtures.js?v=19c9088278";
import { initBacktest } from "./js/charts.js?v=19c9088278";
import { initTrackRecord } from "./js/track.js?v=19c9088278";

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
