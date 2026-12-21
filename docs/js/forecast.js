// Season Forecast tab: summary strip and the sortable forecast table.
import { state } from "./state.js?v=19c9088278";
import { esc, fmtPct, heatStyle } from "./util.js?v=19c9088278";

function buildRankMaps(standings) {
  const byCurrent = [...standings].sort(
    (a, b) => b.pts - a.pts || b.gd - a.gd || b.gf - a.gf || a.team.localeCompare(b.team)
  );
  const byProjected = [...standings].sort(
    (a, b) => b.exp_points - a.exp_points || a.exp_position - b.exp_position
  );
  const currentRank = {};
  const projRank = {};
  byCurrent.forEach((r, idx) => { currentRank[r.team] = idx + 1; });
  byProjected.forEach((r, idx) => { projRank[r.team] = idx + 1; });
  return { currentRank, projRank };
}

function standingTrendBadge(team, currentRankMap, projRankMap) {
  const cur = currentRankMap[team];
  const proj = projRankMap[team];
  if (cur < proj) {
    return `<span class="trend-badge trend-up" data-tip="Currently #${cur} vs. projected #${proj} (better than projected)">▲</span>`;
  }
  if (cur > proj) {
    return `<span class="trend-badge trend-down" data-tip="Currently #${cur} vs. projected #${proj} (worse than projected)">▼</span>`;
  }
  return `<span class="trend-badge trend-flat" data-tip="Currently #${cur}, matching projected #${proj}">—</span>`;
}

function teamNameHtml(team) {
  const safe = esc(team);
  if (team === "Manchester City") {
    return `<span data-tip="Could be relegated">${safe}*</span>`;
  }
  return `<span>${safe}</span>`;
}

// A row of labelled stat boxes with a hover tip, shared by the summary and track-record strips.
export function statBoxesHtml(boxes) {
  return boxes
    .map((b) => `<div class="stat-box" data-tip="${esc(b.tip)}"><div class="stat-label">${esc(b.label)} <span class="info-dot">?</span></div><div class="stat-value">${esc(b.value)}</div></div>`)
    .join("");
}

export function renderSummary() {
  const m = state.data.meta;
  document.getElementById("subtitle-season").textContent = `${m.season_label} Season`;
  document.getElementById("subtitle-date").textContent = `Data through ${m.last_match_date}`;
  document.getElementById("footer-generated").textContent = m.generated_at;

  const leader = [...state.data.standings].sort((a, b) => b.p_title - a.p_title)[0];
  const homeBoostPct = Math.round((Math.exp(m.home_adv) - 1) * 100);
  const drawPct = Math.round(-m.rho * 100);
  const drawLabel = drawPct > 0 ? `+${drawPct}% draws` : `${drawPct}% draws`;
  document.getElementById("summary-strip").innerHTML = statBoxesHtml([
    { label: "Matches Played", value: `${m.matches_played} / ${m.matches_played + m.fixtures_remaining}`, tip: "Premier League games finished so far out of 380 total." },
    { label: "Title Favourite", value: leader ? `${leader.team} (${fmtPct(leader.p_title)})` : "—", tip: "Club most likely to finish 1st across 10,000 simulated seasons." },
    { label: "Home Advantage", value: `+${homeBoostPct}% goals`, tip: `Home teams score roughly ${homeBoostPct}% more expected goals than away teams. (Model coefficient: home_adv = +${m.home_adv.toFixed(3)} log-goals.)` },
    { label: "Low-Score Boost", value: drawLabel, tip: `Small correction for 0–0 and 1–1 draws so simulated scorelines match real football. (Model coefficient: Dixon-Coles ρ = ${m.rho.toFixed(3)}.)` },
  ]);
}

export function renderTable() {
  const { sortKey, sortDir } = state;
  const rows = [...state.data.standings];
  rows.sort((a, b) => {
    const va = a[sortKey];
    const vb = b[sortKey];
    if (typeof va === "string") return sortDir === "asc" ? va.localeCompare(vb) : vb.localeCompare(va);
    return sortDir === "asc" ? va - vb : vb - va;
  });

  document.querySelectorAll("#forecast-table th").forEach((th) => {
    th.classList.remove("sort-asc", "sort-desc");
    if (th.dataset.sort === sortKey) {
      th.classList.add(sortDir === "asc" ? "sort-asc" : "sort-desc");
    }
  });

  const { currentRank, projRank } = buildRankMaps(state.data.standings);
  const isDefaultOrder = sortKey === "exp_points" && sortDir === "desc";
  const tbody = document.getElementById("forecast-tbody");
  tbody.innerHTML = rows
    .map((r, i) => {
      const divider = isDefaultOrder && (i === 4 || i === 17) ? "zone-divider" : "";
      const attCls = r.attack >= 0 ? "rating-pos" : "rating-neg";
      const dfnCls = r.defence >= 0 ? "rating-pos" : "rating-neg";
      return `
        <tr class="${divider}">
          <td class="col-rank">${i + 1}</td>
          <td class="col-team"><span class="team-cell">${standingTrendBadge(r.team, currentRank, projRank)}${teamNameHtml(r.team)}</span></td>
          <td class="num col-grp-table">${r.mp}</td>
          <td class="num col-grp-desktop">${r.gd > 0 ? "+" + r.gd : r.gd}</td>
          <td class="num col-grp-table"><strong>${r.pts}</strong></td>
          <td class="num col-grp-ratings ${attCls}">${r.attack >= 0 ? "+" : ""}${r.attack.toFixed(2)}</td>
          <td class="num col-grp-ratings ${dfnCls}">${r.defence >= 0 ? "+" : ""}${r.defence.toFixed(2)}</td>
          <td class="num col-grp-table col-grp-ratings"><strong>${r.exp_points.toFixed(1)}</strong></td>
          <td class="num heat-cell col-grp-odds" style="${heatStyle(r.p_title, "--heat-gold")}">${fmtPct(r.p_title)}</td>
          <td class="num heat-cell col-grp-odds" style="${heatStyle(r.p_top4, "--heat-blue")}">${fmtPct(r.p_top4)}</td>
          <td class="num heat-cell col-grp-odds" style="${heatStyle(r.p_relegation, "--heat-coral")}">${fmtPct(r.p_relegation)}</td>
        </tr>`;
    })
    .join("");
}

export function initTableSort() {
  document.querySelectorAll("#forecast-table th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (key === "rank") return;
      if (state.sortKey === key) {
        state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
      } else {
        state.sortKey = key;
        state.sortDir = key === "team" ? "asc" : "desc";
      }
      renderTable();
    });
  });

  const toggle = document.getElementById("mobile-view-toggle");
  const table = document.getElementById("forecast-table");
  if (toggle && table) {
    toggle.addEventListener("click", (e) => {
      const btn = e.target.closest(".mv-btn");
      if (!btn) return;
      table.setAttribute("data-mobile-view", btn.dataset.view);
      toggle.querySelectorAll(".mv-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
    });
  }
}
