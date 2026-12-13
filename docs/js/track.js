// Track Record tab: how the model's pre-kickoff predictions did this season.
import { state } from "./state.js";
import { esc, fillClubSelect, probBarHtml } from "./util.js";
import { statBoxesHtml } from "./forecast.js";

export function renderTrackRecord() {
  const tr = state.data.track_record || { summary: { n: 0, hits: 0, accuracy: 0 }, matches: [] };
  const s = tr.summary;
  document.getElementById("track-summary").innerHTML = statBoxesHtml([
    { label: "Matches Scored", value: `${s.n}`, tip: "Matches in this season predicted before kickoff without peeking at results." },
    { label: "Top-Pick Accuracy", value: s.n ? `${(s.accuracy * 100).toFixed(1)}% (${s.hits}/${s.n})` : "—", tip: "How often the model's single most likely outcome (Home, Draw, or Away) won." },
    { label: "Brier Score", value: s.brier !== undefined ? s.brier.toFixed(4) : "—", tip: "Measures how close predicted win/draw/loss odds were to what happened. Lower is better." },
    { label: "Log Loss", value: s.log_loss !== undefined ? s.log_loss.toFixed(4) : "—", tip: "Heavily penalizes being very confident in the wrong result. Lower is better." },
  ]);

  const club = document.getElementById("track-filter").value;
  const rows = club === "ALL" ? tr.matches : tr.matches.filter((m) => m.home === club || m.away === club);
  const tbody = document.getElementById("track-tbody");
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="6">No scored matches available.</td></tr>';
    return;
  }
  const pickLabel = { H: "Home", D: "Draw", A: "Away" };
  tbody.innerHTML = rows
    .map((m) => {
      const score = m.home_goals !== null ? `${m.home_goals} – ${m.away_goals}` : esc(m.result);
      const badge = m.hit
        ? '<span class="badge-hit">✓ Hit</span>'
        : '<span class="badge-miss">✗ Miss</span>';
      return `
        <tr>
          <td>${esc(m.date)}</td>
          <td><strong>${esc(m.home)}</strong> vs. <strong>${esc(m.away)}</strong></td>
          <td class="num"><strong>${score}</strong></td>
          <td>${probBarHtml(m.p_home, m.p_draw)}</td>
          <td class="num">${esc(pickLabel[m.top_pick] || m.top_pick)}</td>
          <td class="num">${badge}</td>
        </tr>`;
    })
    .join("");
}

export function initTrackRecord() {
  const sel = document.getElementById("track-filter");
  fillClubSelect(sel, state.data.standings.map((s) => s.team).sort());
  sel.addEventListener("change", renderTrackRecord);
  renderTrackRecord();
}
