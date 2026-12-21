// Track Record tab: how the model's pre-kickoff predictions did this season.
import { state } from "./state.js?v=19c9088278";
import { esc, fillClubSelect, probBarHtml } from "./util.js?v=19c9088278";
import { statBoxesHtml } from "./forecast.js?v=19c9088278";
import { skillChartSvg, formatPercent } from "./skill-chart.js?v=19c9088278";

const CARDS_PER_PAGE = 30;
const PICK_LABEL = { H: "Home", D: "Draw", A: "Away" };

let cardsShown = CARDS_PER_PAGE;
let cardsFilter = "";

function scoreText(match) {
  if (match.home_goals === null) return esc(match.result);
  return `${match.home_goals} – ${match.away_goals}`;
}

function hitBadgeHtml(match) {
  if (match.hit) return '<span class="badge-hit">✓ Hit</span>';
  return '<span class="badge-miss">✗ Miss</span>';
}

function renderSummary(summary) {
  document.getElementById("track-summary").innerHTML = statBoxesHtml([
    { label: "Matches Scored", value: `${summary.n}`, tip: "Matches in this season predicted before kickoff without peeking at results." },
    { label: "Top-Pick Accuracy", value: summary.n ? `${(summary.accuracy * 100).toFixed(1)}% (${summary.hits}/${summary.n})` : "—", tip: "How often the model's single most likely outcome (Home, Draw, or Away) won." },
    { label: "Brier Score", value: summary.brier !== undefined ? summary.brier.toFixed(4) : "—", tip: "Measures how close predicted win/draw/loss odds were to what happened. Lower is better." },
    { label: "Log Loss", value: summary.log_loss !== undefined ? summary.log_loss.toFixed(4) : "—", tip: "Heavily penalizes being very confident in the wrong result. Lower is better." },
  ]);
}

function renderSkillChart(series) {
  const card = document.getElementById("skill-card");
  if (!series || series.length < 2) {
    card.hidden = true;
    return;
  }
  card.hidden = false;
  document.getElementById("skill-now").textContent = `${formatPercent(series[series.length - 1].pct)} now`;
  document.getElementById("skill-chart").innerHTML = skillChartSvg(series);
}

function matchRowHtml(match) {
  return `
        <tr>
          <td>${esc(match.date)}</td>
          <td><strong>${esc(match.home)}</strong> vs. <strong>${esc(match.away)}</strong></td>
          <td class="num"><strong>${scoreText(match)}</strong></td>
          <td>${probBarHtml(match.p_home, match.p_draw)}</td>
          <td class="num">${esc(PICK_LABEL[match.top_pick] || match.top_pick)}</td>
          <td class="num">${hitBadgeHtml(match)}</td>
        </tr>`;
}

function matchCardHtml(match) {
  const homeShare = Math.round(match.p_home * 100);
  const drawShare = Math.round(match.p_draw * 100);
  const awayShare = Math.max(0, 100 - homeShare - drawShare);
  return `
    <article class="match-card">
      <div class="match-card-top">
        <span class="match-card-date">${esc(match.date)}</span>
        ${hitBadgeHtml(match)}
      </div>
      <div class="match-card-teams">
        <strong>${esc(match.home)}</strong>
        <span class="match-card-score">${scoreText(match)}</span>
        <strong class="match-card-away">${esc(match.away)}</strong>
      </div>
      ${probBarHtml(match.p_home, match.p_draw, match.result)}
      <div class="prob-labels">
        <span style="width:${homeShare}%">Home</span>
        <span style="width:${drawShare}%">Draw</span>
        <span style="width:${awayShare}%">Away</span>
      </div>
    </article>`;
}

function renderCards(matches, club) {
  if (cardsFilter !== club) {
    cardsFilter = club;
    cardsShown = CARDS_PER_PAGE;
  }
  const container = document.getElementById("track-cards");
  const visible = matches.slice(0, cardsShown);
  const remaining = matches.length - visible.length;
  const showMoreHtml = remaining > 0
    ? `<button class="show-more" type="button" id="track-show-more">Show ${Math.min(CARDS_PER_PAGE, remaining)} more (${remaining} left)</button>`
    : "";
  container.innerHTML = visible.map(matchCardHtml).join("") + showMoreHtml;

  const button = document.getElementById("track-show-more");
  if (button) {
    button.addEventListener("click", () => {
      cardsShown += CARDS_PER_PAGE;
      renderCards(matches, club);
    });
  }
}

export function renderTrackRecord() {
  const record = state.data.track_record || { summary: { n: 0, hits: 0, accuracy: 0 }, matches: [] };
  renderSummary(record.summary);
  renderSkillChart(record.skill);

  const club = document.getElementById("track-filter").value;
  const matches = club === "ALL"
    ? record.matches
    : record.matches.filter((m) => m.home === club || m.away === club);

  const tbody = document.getElementById("track-tbody");
  if (!matches.length) {
    tbody.innerHTML = '<tr><td colspan="6">No scored matches available.</td></tr>';
    document.getElementById("track-cards").innerHTML = '<p class="panel-note">No scored matches available.</p>';
    return;
  }
  tbody.innerHTML = matches.map(matchRowHtml).join("");
  renderCards(matches, club);
}

export function initTrackRecord() {
  const select = document.getElementById("track-filter");
  fillClubSelect(select, state.data.standings.map((s) => s.team).sort());
  select.addEventListener("change", renderTrackRecord);
  renderTrackRecord();
}
