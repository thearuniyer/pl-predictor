// Entry point. Loads data.json, then hands it to one module per tab.
// ES modules need the page to be served over http (`python -m http.server 8000 -d docs`),
// which `fetch("data.json")` already required.
import { state } from "./js/state.js?v=aa37421b2a";
import { initTheme, initTabs } from "./js/ui.js?v=aa37421b2a";
import { initDataTips } from "./js/tooltips.js?v=aa37421b2a";
import { renderSummary, renderTable, initTableSort } from "./js/forecast.js?v=aa37421b2a";
import { initFixtures } from "./js/fixtures.js?v=aa37421b2a";
import { initBacktest } from "./js/charts.js?v=aa37421b2a";
import { initTrackRecord } from "./js/track.js?v=aa37421b2a";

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
