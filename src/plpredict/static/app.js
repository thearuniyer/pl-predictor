let DATA = null;
let sortKey = "exp_points";
let sortDir = "desc";
let activeMetric = "brier";
let fixturesView = "club";

const CLUB_CRESTS = {
  "Arsenal": ["#EF0107", "#FFFFFF", "ARS"],
  "Aston Villa": ["#670E36", "#95BFE5", "AVL"],
  "AFC Bournemouth": ["#DA291C", "#111111", "BOU"],
  "Brentford": ["#E30613", "#FFFFFF", "BRE"],
  "Brighton and Hove Albion": ["#0057B8", "#FFFFFF", "BHA"],
  "Burnley": ["#6C1D45", "#99D6EA", "BUR"],
  "Chelsea": ["#034694", "#FFFFFF", "CHE"],
  "Coventry": ["#68A8DF", "#FFFFFF", "COV"],
  "Crystal Palace": ["#1B458F", "#C4122E", "CRY"],
  "Everton": ["#003399", "#FFFFFF", "EVE"],
  "Fulham": ["#111111", "#FFFFFF", "FUL"],
  "Hull City": ["#F5971D", "#111111", "HUL"],
  "Ipswich Town": ["#0054A6", "#FFFFFF", "IPS"],
  "Leeds United": ["#1D428A", "#FFCD00", "LEE"],
  "Leicester City": ["#003090", "#FDBE11", "LEI"],
  "Liverpool": ["#C8102E", "#FFFFFF", "LIV"],
  "Luton Town": ["#F78F1E", "#002D62", "LUT"],
  "Manchester City": ["#6CABDD", "#1C2C5B", "MCI"],
  "Manchester United": ["#DA291C", "#FBE122", "MUN"],
  "Newcastle United": ["#241F20", "#FFFFFF", "NEW"],
  "Nottingham Forest": ["#DD0000", "#FFFFFF", "NFO"],
  "Sheffield United": ["#EE2737", "#111111", "SHU"],
  "Southampton": ["#D71920", "#FFFFFF", "SOU"],
  "Sunderland": ["#EB172B", "#FFFFFF", "SUN"],
  "Tottenham Hotspur": ["#132257", "#FFFFFF", "TOT"],
  "West Ham United": ["#7A263A", "#1BB1E7", "WHU"],
  "Wolverhampton Wanderers": ["#FDB913", "#231F20", "WOL"],
};

function clubCrestSvg(team) {
  const entry = CLUB_CRESTS[team];
  const primary = entry ? entry[0] : "#555e6b";
  const secondary = entry ? entry[1] : "#ffffff";
  const code = entry ? entry[2] : team.slice(0, 3).toUpperCase();
  return `<svg class="club-crest" viewBox="0 0 24 24" aria-hidden="true">
    <path d="M12 2 L21 5 V12 C21 17.2 17 20.8 12 22 C7 20.8 3 17.2 3 12 V5 Z" fill="${primary}" stroke="${secondary}" stroke-width="1.3"/>
    <text x="12" y="14.5" text-anchor="middle" font-size="6.8" font-weight="800" fill="${secondary}" font-family="system-ui, sans-serif">${code}</text>
  </svg>`;
}

function showTooltip(event, html) {
  const tip = document.getElementById("chart-tooltip");
  tip.innerHTML = html;
  tip.hidden = false;
  positionTooltip(event);
}

function positionTooltip(event) {
  const tip = document.getElementById("chart-tooltip");
  if (tip.hidden) return;
  const pad = 12;
  const rect = tip.getBoundingClientRect();
  let left = event.clientX + pad;
  let top = event.clientY - rect.height - pad;
  if (left + rect.width > window.innerWidth - 8) {
    left = event.clientX - rect.width - pad;
  }
  if (top < 8) {
    top = event.clientY + pad;
  }
  tip.style.left = `${Math.max(8, left)}px`;
  tip.style.top = `${top}px`;
}

function hideTooltip() {
  document.getElementById("chart-tooltip").hidden = true;
}

function initDataTips() {
  document.addEventListener("mouseover", (e) => {
    const el = e.target.closest("[data-tip]");
    if (el) showTooltip(e, el.dataset.tip);
  });
  document.addEventListener("mousemove", (e) => {
    if (e.target.closest("[data-tip]") || e.target.closest("[data-chart-tip]")) {
      positionTooltip(e);
    }
  });
  document.addEventListener("mouseout", (e) => {
    if (e.target.closest("[data-tip]")) hideTooltip();
  });
}

function initTheme() {
  const saved = localStorage.getItem("plpredict-theme") || "light";
  applyTheme(saved);
  document.getElementById("theme-toggle").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    applyTheme(next);
    localStorage.setItem("plpredict-theme", next);
  });
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  document.getElementById("theme-icon").textContent = theme === "dark" ? "☀" : "☾";
  document.getElementById("theme-label").textContent = theme === "dark" ? "Light" : "Dark";
}

function initTabs() {
  const tabs = document.querySelectorAll(".tab");
  tabs.forEach((btn) => {
    btn.addEventListener("click", () => {
      tabs.forEach((t) => {
        t.classList.remove("active");
        t.setAttribute("aria-selected", "false");
      });
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });
}

function fmtPct(p) {
  const pct = p * 100;
  if (pct <= 0) return "—";
  if (pct < 1) return "<1%";
  if (pct > 99 && pct < 100) return ">99%";
  if (pct >= 99.95) return "100%";
  return `${Math.round(pct)}%`;
}

function heatStyle(p, rgbVar) {
  if (p <= 0) return "";
  const alpha = Math.min(0.65, 0.08 + Math.pow(p, 0.7) * 0.58);
  return `background-color: rgba(var(${rgbVar}), ${alpha.toFixed(3)})`;
}

function renderSummary() {
  const m = DATA.meta;
  document.getElementById("subtitle").textContent =
    `${m.season_label} Season · Data through ${m.last_match_date} · Generated ${m.generated_at}`;
  document.getElementById("sims-count").textContent = m.n_sims.toLocaleString();

  const leader = [...DATA.standings].sort((a, b) => b.p_title - a.p_title)[0];
  const boxes = [
    { label: "Matches Played", value: `${m.matches_played} / ${m.matches_played + m.fixtures_remaining}`, tip: "Premier League games finished so far out of 380 total." },
    { label: "Title Favourite", value: leader ? `${leader.team} (${fmtPct(leader.p_title)})` : "—", tip: "Club most likely to finish 1st across 10,000 simulated seasons." },
    { label: "Home Advantage", value: `+${m.home_adv.toFixed(2)} log-goals`, tip: "Extra scoring boost for the home team (~35% more expected goals than away)." },
    { label: "Dixon-Coles ρ", value: m.rho.toFixed(3), tip: "Small adjustment that fixes how often low-scoring games (0–0, 1–0, 0–1, 1–1) happen." },
  ];
  document.getElementById("summary-strip").innerHTML = boxes
    .map((b) => `<div class="stat-box" data-tip="${b.tip}"><div class="stat-label">${b.label} <span class="info-dot">?</span></div><div class="stat-value">${b.value}</div></div>`)
    .join("");
}

function renderTable() {
  const rows = [...DATA.standings];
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
          <td class="col-team"><span class="team-cell">${clubCrestSvg(r.team)}<span>${r.team}</span></span></td>
          <td class="num">${r.mp}</td>
          <td class="num">${r.gd > 0 ? "+" + r.gd : r.gd}</td>
          <td class="num"><strong>${r.pts}</strong></td>
          <td class="num ${attCls}">${r.attack >= 0 ? "+" : ""}${r.attack.toFixed(2)}</td>
          <td class="num ${dfnCls}">${r.defence >= 0 ? "+" : ""}${r.defence.toFixed(2)}</td>
          <td class="num"><strong>${r.exp_points.toFixed(1)}</strong></td>
          <td class="num heat-cell" style="${heatStyle(r.p_title, "--heat-gold")}">${fmtPct(r.p_title)}</td>
          <td class="num heat-cell" style="${heatStyle(r.p_top4, "--heat-blue")}">${fmtPct(r.p_top4)}</td>
          <td class="num heat-cell" style="${heatStyle(r.p_relegation, "--heat-coral")}">${fmtPct(r.p_relegation)}</td>
        </tr>`;
    })
    .join("");
}

function initTableSort() {
  document.querySelectorAll("#forecast-table th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (key === "rank") return;
      if (sortKey === key) {
        sortDir = sortDir === "desc" ? "asc" : "desc";
      } else {
        sortKey = key;
        sortDir = key === "team" ? "asc" : "desc";
      }
      renderTable();
    });
  });
}

function initFixtures() {
  const clubs = DATA.standings.map((s) => s.team).sort();
  const sel = document.getElementById("club-filter");
  clubs.forEach((c) => {
    const opt = document.createElement("option");
    opt.value = c;
    opt.textContent = c;
    sel.appendChild(opt);
  });
  sel.addEventListener("change", renderFixtures);

  const hasDates = DATA.fixtures.some((f) => f.date);
  if (hasDates) {
    fixturesView = "schedule";
  }
  const pills = document.querySelectorAll("#fixtures-view-pills .pill");
  pills.forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === fixturesView);
    btn.addEventListener("click", () => {
      pills.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      fixturesView = btn.dataset.view;
      renderFixtures();
    });
  });
  renderFixtures();
}

function fixtureRowHtml(f) {
  const ph = Math.round(f.p_home * 100);
  const pd = Math.round(f.p_draw * 100);
  const pa = Math.max(0, 100 - ph - pd);
  const meta = f.date ? `<span class="fixture-date">${f.matchweek ? "MW" + f.matchweek + " · " : ""}${f.date}</span>` : "";
  return `
    <div class="fixture-row">
      <div class="fixture-top">
        <span class="fixture-teams">${meta}${f.home} vs. ${f.away}</span>
        <span class="fixture-xg" data-tip="Expected Goals (xG): average goals our model expects each team to score in this match.">${f.xg_home.toFixed(2)} – ${f.xg_away.toFixed(2)} xG</span>
      </div>
      <div class="prob-bar">
        <div class="prob-h" style="width:${ph}%">${ph >= 12 ? ph + "%" : ""}</div>
        <div class="prob-d" style="width:${pd}%">${pd >= 12 ? pd + "%" : ""}</div>
        <div class="prob-a" style="width:${pa}%">${pa >= 12 ? pa + "%" : ""}</div>
      </div>
    </div>`;
}

function renderFixtures() {
  const selected = document.getElementById("club-filter").value;
  const container = document.getElementById("fixtures-container");

  if (fixturesView === "schedule") {
    const filtered = selected === "ALL"
      ? DATA.fixtures
      : DATA.fixtures.filter((f) => f.home === selected || f.away === selected);
    container.innerHTML = `
      <div class="club-card" style="grid-column: 1 / -1;">
        <div class="club-card-header">
          <span>${selected === "ALL" ? "Upcoming Match Schedule" : selected + " — Remaining Schedule"}</span>
          <span class="club-card-count">${filtered.length} matches</span>
        </div>
        ${filtered.map(fixtureRowHtml).join("") || '<div class="fixture-row">No remaining fixtures.</div>'}
      </div>`;
    return;
  }

  const clubs = selected === "ALL" ? DATA.standings.map((s) => s.team) : [selected];
  container.innerHTML = clubs
    .map((club) => {
      const list = DATA.fixtures.filter((f) => f.home === club || f.away === club);
      return `
        <div class="club-card">
          <div class="club-card-header">
            <span>${club}</span>
            <span class="club-card-count">${list.length} remaining</span>
          </div>
          ${list.map(fixtureRowHtml).join("") || '<div class="fixture-row">No remaining fixtures.</div>'}
        </div>`;
    })
    .join("");
}

function initBacktest() {
  document.querySelectorAll("#metric-pills .pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#metric-pills .pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeMetric = btn.dataset.metric;
      renderBacktest();
    });
  });
  renderBacktest();
  renderRatingsScatter();
  renderCalibration();
}

function renderBacktest() {
  const bt = DATA.backtest || [];
  const tbody = document.getElementById("backtest-tbody");
  if (!bt.length) {
    tbody.innerHTML = '<tr><td colspan="5">No backtest data available.</td></tr>';
    document.getElementById("bt-chart").innerHTML = "<p class='panel-note'>Backtest skipped.</p>";
    return;
  }

  tbody.innerHTML = bt
    .map((row) => {
      const m = row.models["plpredict model"]?.[activeMetric];
      const c = row.models["climatology baseline"]?.[activeMetric];
      const s = row.models["538 SPI (archived)"]?.[activeMetric];
      const vals = [m, c, s].filter((v) => typeof v === "number");
      const best = Math.min(...vals);
      return `
        <tr>
          <td><strong>${row.label}</strong></td>
          <td class="num">${row.n}</td>
          <td class="num ${m === best ? "best-cell" : ""}">${m !== undefined ? m.toFixed(4) : "—"}</td>
          <td class="num ${c === best ? "best-cell" : ""}">${c !== undefined ? c.toFixed(4) : "—"}</td>
          <td class="num ${s === best ? "best-cell" : ""}">${s !== undefined ? s.toFixed(4) : "—"}</td>
        </tr>`;
    })
    .join("");

  // SVG grouped bar chart
  const W = 520, H = 260, pad = { t: 16, r: 16, b: 36, l: 46 };
  const plotW = W - pad.l - pad.r;
  const plotH = H - pad.t - pad.b;

  const allVals = bt.flatMap((r) =>
    ["plpredict model", "climatology baseline", "538 SPI (archived)"]
      .map((k) => r.models[k]?.[activeMetric])
      .filter((v) => typeof v === "number")
  );
  const yMin = Math.max(0, Math.min(...allVals) * 0.9);
  const yMax = Math.max(...allVals) * 1.05;
  const yScale = (v) => pad.t + plotH - ((v - yMin) / (yMax - yMin || 1)) * plotH;

  const groupW = plotW / bt.length;
  const barW = Math.max(4, Math.min(12, groupW / 4.2));
  const series = [
    { key: "plpredict model", color: "var(--accent-blue)" },
    { key: "climatology baseline", color: "var(--accent-gray)" },
    { key: "538 SPI (archived)", color: "var(--accent-coral)" },
  ];

  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  for (let i = 0; i <= 4; i++) {
    const val = yMin + ((yMax - yMin) * i) / 4;
    const y = yScale(val);
    svg += `<line x1="${pad.l}" y1="${y}" x2="${W - pad.r}" y2="${y}" stroke="var(--border)" />`;
    svg += `<text x="${pad.l - 6}" y="${y + 4}" text-anchor="end" font-size="10" fill="var(--muted)">${val.toFixed(2)}</text>`;
  }

  bt.forEach((row, idx) => {
    const gx = pad.l + idx * groupW + groupW / 2;
    const mVal = row.models["plpredict model"]?.[activeMetric];
    const cVal = row.models["climatology baseline"]?.[activeMetric];
    const sVal = row.models["538 SPI (archived)"]?.[activeMetric];
    const tipHtml = `<strong>${row.label} (${row.n} matches)</strong>`
      + (mVal !== undefined ? `plpredict: ${mVal.toFixed(4)}<br>` : "")
      + (cVal !== undefined ? `Climatology: ${cVal.toFixed(4)}<br>` : "")
      + (sVal !== undefined ? `538 SPI: ${sVal.toFixed(4)}` : "");
    series.forEach((s, si) => {
      const val = row.models[s.key]?.[activeMetric];
      if (typeof val !== "number") return;
      const x = gx + (si - 1) * (barW + 2) - barW / 2;
      const y = yScale(val);
      const h = Math.max(1, pad.t + plotH - y);
      svg += `<rect class="svg-interactive" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW}" height="${h.toFixed(1)}" fill="${s.color}" rx="1" opacity="0.88" data-chart-tip="${tipHtml.replace(/"/g, "&quot;")}" />`;
    });
    svg += `<text x="${gx}" y="${H - 12}" text-anchor="middle" font-size="10" fill="var(--muted)">${row.label.slice(0, 4)}</text>`;
  });
  svg += "</svg>";
  const wrap = document.getElementById("bt-chart");
  wrap.innerHTML = svg;
  bindChartTips(wrap);
}

function bindChartTips(container) {
  container.querySelectorAll("[data-chart-tip]").forEach((el) => {
    el.addEventListener("mouseenter", (e) => showTooltip(e, el.dataset.chartTip));
    el.addEventListener("mouseleave", hideTooltip);
  });
}

function renderRatingsScatter() {
  const teams = DATA.standings;
  const W = 760, H = 360, pad = { t: 22, r: 40, b: 38, l: 50 };
  const plotW = W - pad.l - pad.r;
  const plotH = H - pad.t - pad.b;

  const xs = teams.map((t) => t.attack);
  const ys = teams.map((t) => t.defence);
  const maxAbs = Math.max(0.5, ...xs.map(Math.abs), ...ys.map(Math.abs)) * 1.15;
  const xScale = (v) => pad.l + ((v + maxAbs) / (2 * maxAbs)) * plotW;
  const yScale = (v) => pad.t + plotH - ((v + maxAbs) / (2 * maxAbs)) * plotH;

  const cx = xScale(0), cy = yScale(0);
  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  svg += `<line x1="${pad.l}" y1="${cy}" x2="${W - pad.r}" y2="${cy}" stroke="var(--border)" stroke-dasharray="3,3" />`;
  svg += `<line x1="${cx}" y1="${pad.t}" x2="${cx}" y2="${H - pad.b}" stroke="var(--border)" stroke-dasharray="3,3" />`;
  svg += `<text x="${W - pad.r}" y="${H - 8}" text-anchor="end" font-size="10" fill="var(--muted)">Attack Strength →</text>`;
  svg += `<text x="${pad.l}" y="${pad.t - 6}" font-size="10" fill="var(--muted)">↑ Defence Strength</text>`;

  teams.forEach((t) => {
    const x = xScale(t.attack);
    const y = yScale(t.defence);
    const color = t.rating >= 0 ? "var(--accent-blue)" : "var(--accent-coral)";
    const short = t.team.replace("Manchester ", "Man ").replace("Brighton and Hove Albion", "Brighton").replace("Wolverhampton Wanderers", "Wolves").replace("Tottenham Hotspur", "Spurs").replace("Nottingham Forest", "Nott'm Forest");
    const tipHtml = `<strong>${t.team}</strong>ATT: ${t.attack >= 0 ? "+" : ""}${t.attack.toFixed(2)} · DEF: ${t.defence >= 0 ? "+" : ""}${t.defence.toFixed(2)}<br>Proj. Pts: ${t.exp_points.toFixed(1)} · Top 4: ${fmtPct(t.p_top4)}`;
    svg += `<circle class="svg-interactive" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="${color}" opacity="0.85" data-chart-tip="${tipHtml.replace(/"/g, "&quot;")}" />`;
    svg += `<text x="${(x + 7).toFixed(1)}" y="${(y + 3).toFixed(1)}" font-size="9.5" fill="var(--ink)" pointer-events="none">${short}</text>`;
  });
  svg += "</svg>";
  const wrap = document.getElementById("ratings-chart");
  wrap.innerHTML = svg;
  bindChartTips(wrap);
}

function renderCalibration() {
  const cal = DATA.calibration || {};
  const m = cal.model;
  const s = cal.spi;
  if (!m || !m.bins || !m.bins.length) {
    document.getElementById("cal-chart").innerHTML = "<p class='panel-note'>Calibration data unavailable.</p>";
    return;
  }

  let note = `Expected Calibration Error (ECE): plpredict ${m.ece.toFixed(4)} (${m.n_outcomes.toLocaleString()} outcome predictions)`;
  if (s && s.bins && s.bins.length) {
    note += ` · 538 SPI ${s.ece.toFixed(4)} (${s.n_outcomes.toLocaleString()} outcome predictions)`;
  }
  document.getElementById("cal-note").textContent = note;

  const W = 520, H = 260, pad = { t: 18, r: 24, b: 36, l: 46 };
  const plotW = W - pad.l - pad.r;
  const plotH = H - pad.t - pad.b;
  const xScale = (v) => pad.l + v * plotW;
  const yScale = (v) => pad.t + plotH - v * plotH;

  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  for (let i = 0; i <= 5; i++) {
    const v = i * 0.2;
    const x = xScale(v), y = yScale(v);
    svg += `<line x1="${pad.l}" y1="${y}" x2="${W - pad.r}" y2="${y}" stroke="var(--border)" />`;
    svg += `<line x1="${x}" y1="${pad.t}" x2="${x}" y2="${H - pad.b}" stroke="var(--border)" />`;
    svg += `<text x="${pad.l - 6}" y="${y + 4}" text-anchor="end" font-size="10" fill="var(--muted)">${Math.round(v * 100)}%</text>`;
    svg += `<text x="${x}" y="${H - 14}" text-anchor="middle" font-size="10" fill="var(--muted)">${Math.round(v * 100)}%</text>`;
  }
  svg += `<line x1="${xScale(0)}" y1="${yScale(0)}" x2="${xScale(1)}" y2="${yScale(1)}" stroke="var(--muted)" stroke-dasharray="4,4" />`;
  svg += `<text x="${W - pad.r}" y="${H - 2}" text-anchor="end" font-size="10" fill="var(--muted)">Predicted Probability →</text>`;
  svg += `<text x="${pad.l}" y="${pad.t - 5}" font-size="10" fill="var(--muted)">↑ Observed Frequency</text>`;

  const drawSeries = (series, color, label) => {
    if (!series || !series.bins || !series.bins.length) return;
    const pts = series.bins.map((b) => `${xScale(b.mean_pred).toFixed(1)},${yScale(b.obs_freq).toFixed(1)}`).join(" ");
    svg += `<polyline fill="none" stroke="${color}" stroke-width="2" points="${pts}" />`;
    series.bins.forEach((b) => {
      const cx = xScale(b.mean_pred).toFixed(1);
      const cy = yScale(b.obs_freq).toFixed(1);
      const tipHtml = `<strong>${label}</strong>Predicted: ${(b.mean_pred * 100).toFixed(1)}%<br>Actually happened: ${(b.obs_freq * 100).toFixed(1)}%<br>Sample: ${b.count.toLocaleString()} outcomes`;
      svg += `<circle class="svg-interactive" cx="${cx}" cy="${cy}" r="5" fill="${color}" opacity="0.9" data-chart-tip="${tipHtml.replace(/"/g, "&quot;")}" />`;
    });
  };

  drawSeries(s, "var(--accent-coral)", "538 SPI");
  drawSeries(m, "var(--accent-blue)", "plpredict");
  svg += "</svg>";
  const wrap = document.getElementById("cal-chart");
  wrap.innerHTML = svg;
  bindChartTips(wrap);
}

function initTrackRecord() {
  const clubs = DATA.standings.map((s) => s.team).sort();
  const sel = document.getElementById("track-filter");
  clubs.forEach((c) => {
    const opt = document.createElement("option");
    opt.value = c;
    opt.textContent = c;
    sel.appendChild(opt);
  });
  sel.addEventListener("change", renderTrackRecord);
  renderTrackRecord();
}

function renderTrackRecord() {
  const tr = DATA.track_record || { summary: { n: 0, hits: 0, accuracy: 0 }, matches: [] };
  const s = tr.summary;
  const boxes = [
    { label: "Matches Scored", value: `${s.n}`, tip: "Matches in this season predicted before kickoff without peeking at results." },
    { label: "Top-Pick Accuracy", value: s.n ? `${(s.accuracy * 100).toFixed(1)}% (${s.hits}/${s.n})` : "—", tip: "How often the model's single most likely outcome (Home, Draw, or Away) won." },
    { label: "Brier Score", value: s.brier !== undefined ? s.brier.toFixed(4) : "—", tip: "Measures how close predicted win/draw/loss odds were to what happened. Lower is better." },
    { label: "Log Loss", value: s.log_loss !== undefined ? s.log_loss.toFixed(4) : "—", tip: "Heavily penalizes being very confident in the wrong result. Lower is better." },
  ];
  document.getElementById("track-summary").innerHTML = boxes
    .map((b) => `<div class="stat-box" data-tip="${b.tip}"><div class="stat-label">${b.label} <span class="info-dot">?</span></div><div class="stat-value">${b.value}</div></div>`)
    .join("");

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
      const ph = Math.round(m.p_home * 100);
      const pd = Math.round(m.p_draw * 100);
      const pa = Math.max(0, 100 - ph - pd);
      const score = m.home_goals !== null ? `${m.home_goals} – ${m.away_goals}` : m.result;
      const badge = m.hit
        ? '<span class="badge-hit">✓ Hit</span>'
        : '<span class="badge-miss">✗ Miss</span>';
      return `
        <tr>
          <td>${m.date}</td>
          <td><strong>${m.home}</strong> vs. <strong>${m.away}</strong></td>
          <td class="num"><strong>${score}</strong></td>
          <td>
            <div class="prob-bar">
              <div class="prob-h" style="width:${ph}%">${ph >= 12 ? ph + "%" : ""}</div>
              <div class="prob-d" style="width:${pd}%">${pd >= 12 ? pd + "%" : ""}</div>
              <div class="prob-a" style="width:${pa}%">${pa >= 12 ? pa + "%" : ""}</div>
            </div>
          </td>
          <td class="num">${pickLabel[m.top_pick] || m.top_pick}</td>
          <td class="num">${badge}</td>
        </tr>`;
    })
    .join("");
}

async function main() {
  initTheme();
  initTabs();
  initDataTips();
  const res = await fetch("data.json");
  DATA = await res.json();
  renderSummary();
  initTableSort();
  renderTable();
  initFixtures();
  initBacktest();
  initTrackRecord();
}

main();
