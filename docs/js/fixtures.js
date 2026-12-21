// Remaining Matches tab: per-club cards or a dated schedule.
import { state } from "./state.js?v=19c9088278";
import { esc, fillClubSelect, probBarHtml } from "./util.js?v=19c9088278";

function fixtureRowHtml(f) {
  const meta = f.date
    ? `<span class="fixture-date">${f.matchweek ? "MW" + esc(f.matchweek) + " · " : ""}${esc(f.date)}</span>`
    : "";
  return `
    <div class="fixture-row">
      <div class="fixture-top">
        <span class="fixture-teams">${meta}${esc(f.home)} vs. ${esc(f.away)}</span>
        <span class="fixture-xg" data-tip="Expected Goals (xG): average goals our model expects each team to score in this match.">${f.xg_home.toFixed(2)} – ${f.xg_away.toFixed(2)} xG</span>
      </div>
      ${probBarHtml(f.p_home, f.p_draw)}
    </div>`;
}

const PAGE = 40;
let shown = PAGE;
let shownKey = "";

export function renderFixtures() {
  const data = state.data;
  const selected = document.getElementById("club-filter").value;
  const container = document.getElementById("fixtures-container");

  if (state.fixturesView === "schedule") {
    const filtered = selected === "ALL"
      ? data.fixtures
      : data.fixtures.filter((f) => f.home === selected || f.away === selected);
    if (shownKey !== selected) {
      shownKey = selected;
      shown = PAGE;
    }
    const visible = filtered.slice(0, shown);
    const more = filtered.length - visible.length;
    container.innerHTML = `
      <div class="club-card" style="grid-column: 1 / -1;">
        <div class="club-card-header">
          <span>${selected === "ALL" ? "Upcoming Match Schedule" : esc(selected) + " — Remaining Schedule"}</span>
          <span class="club-card-count">${filtered.length} matches</span>
        </div>
        ${visible.map(fixtureRowHtml).join("") || '<div class="fixture-row">No remaining fixtures.</div>'}
        ${more > 0 ? `<button class="show-more" type="button" id="show-more">Show ${Math.min(PAGE, more)} more (${more} left)</button>` : ""}
      </div>`;
    const btn = document.getElementById("show-more");
    if (btn) {
      btn.addEventListener("click", () => {
        shown += PAGE;
        renderFixtures();
      });
    }
    return;
  }

  const clubs = selected === "ALL" ? data.standings.map((s) => s.team) : [selected];
  container.innerHTML = clubs
    .map((club) => {
      const list = data.fixtures.filter((f) => f.home === club || f.away === club);
      return `
        <div class="club-card">
          <div class="club-card-header">
            <span>${esc(club)}</span>
            <span class="club-card-count">${list.length} remaining</span>
          </div>
          ${list.map(fixtureRowHtml).join("") || '<div class="fixture-row">No remaining fixtures.</div>'}
        </div>`;
    })
    .join("");
}

export function initFixtures() {
  const sel = document.getElementById("club-filter");
  fillClubSelect(sel, state.data.standings.map((s) => s.team).sort());
  sel.addEventListener("change", renderFixtures);

  if (state.data.fixtures.some((f) => f.date)) {
    state.fixturesView = "schedule";
  }
  const pills = document.querySelectorAll("#fixtures-view-pills .pill");
  pills.forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === state.fixturesView);
    btn.addEventListener("click", () => {
      pills.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.fixturesView = btn.dataset.view;
      renderFixtures();
    });
  });
  renderFixtures();
}
