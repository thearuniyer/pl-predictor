// Backtest & Ratings tab: season-by-season dumbbell chart, calibration plot, ratings map and tables.
// The charts are hand-built SVG strings, so every value from data.json goes through esc().
// All three are drawn in a portrait box (about 340 wide) so they fit a phone without scrolling.
import { state } from "./state.js?v=19c9088278";
import { esc, fmtPct, clubCode } from "./util.js?v=19c9088278";
import { bindChartTips } from "./tooltips.js?v=19c9088278";

const MODEL = "plpredict model";
const CLIMATOLOGY = "climatology baseline";
const SPI = "538 SPI (archived)";

const CHART_WIDTH = 340;
const EDGE_BAR_PERCENT_PER_POINT = 5;

function metricValue(row, modelName, metric) {
  return row.models[modelName]?.[metric];
}

function isNumber(value) {
  return typeof value === "number";
}

function edgeOverBaseline(row, metric) {
  const model = metricValue(row, MODEL, metric);
  const baseline = metricValue(row, CLIMATOLOGY, metric);
  if (!isNumber(model) || !isNumber(baseline)) return null;
  return (1 - model / baseline) * 100;
}

// --- season table and list -------------------------------------------------------------------

function tableRowHtml(row, metric) {
  const model = metricValue(row, MODEL, metric);
  const baseline = metricValue(row, CLIMATOLOGY, metric);
  const spi = metricValue(row, SPI, metric);
  const best = Math.min(...[model, baseline, spi].filter(isNumber));
  const cell = (value) => {
    const text = value !== undefined ? value.toFixed(4) : "—";
    return `<td class="num ${value === best ? "best-cell" : ""}">${text}</td>`;
  };
  return `
        <tr>
          <td><strong>${esc(row.label)}</strong></td>
          <td class="num">${row.n}</td>
          ${cell(model)}${cell(baseline)}${cell(spi)}
        </tr>`;
}

function seasonListRowHtml(row, metric) {
  const model = metricValue(row, MODEL, metric);
  const edge = edgeOverBaseline(row, metric);
  const edgeText = edge === null ? "—" : `${edge >= 0 ? "+" : ""}${edge.toFixed(1)}%`;
  const barWidth = edge === null ? 0 : Math.max(0, Math.min(100, edge * EDGE_BAR_PERCENT_PER_POINT));
  return `
        <div class="season-row">
          <strong class="season-row-label">${esc(row.label)}</strong>
          <span class="season-row-score">${isNumber(model) ? model.toFixed(3) : "—"}</span>
          <div class="season-row-track"><div class="season-row-fill" style="width:${barWidth.toFixed(0)}%"></div></div>
          <span class="season-row-edge">${edgeText}</span>
        </div>`;
}

// --- season-by-season dumbbell chart ----------------------------------------------------------

function dumbbellScale(rows, metric) {
  const values = rows.flatMap((row) =>
    [MODEL, CLIMATOLOGY, SPI].map((name) => metricValue(row, name, metric)).filter(isNumber)
  );
  const low = Math.min(...values);
  const high = Math.max(...values);
  const margin = (high - low) * 0.08 || 0.01;
  return { low: low - margin, high: high + margin };
}

function dumbbellRowSvg(row, metric, y, xScale, plot) {
  const model = metricValue(row, MODEL, metric);
  const baseline = metricValue(row, CLIMATOLOGY, metric);
  const spi = metricValue(row, SPI, metric);
  const tipHtml = `<strong>${esc(row.label)} (${row.n} matches)</strong>`
    + (isNumber(model) ? `plpredict: ${model.toFixed(4)}<br>` : "")
    + (isNumber(baseline) ? `Climatology: ${baseline.toFixed(4)}<br>` : "")
    + (isNumber(spi) ? `538 SPI: ${spi.toFixed(4)}` : "");

  let svg = `<text x="0" y="${y + 4}" font-size="11" fill="var(--muted)">${esc(row.label)}</text>`;
  if (isNumber(model) && isNumber(baseline)) {
    svg += `<line x1="${xScale(model).toFixed(1)}" y1="${y}" x2="${xScale(baseline).toFixed(1)}" y2="${y}" stroke="var(--accent-blue)" stroke-width="2" />`;
  }
  if (isNumber(baseline)) {
    svg += `<rect x="${(xScale(baseline) - 4.5).toFixed(1)}" y="${y - 4.5}" width="9" height="9" fill="var(--accent-gray)" />`;
  }
  if (isNumber(spi)) {
    svg += `<rect x="${(xScale(spi) - 4).toFixed(1)}" y="${y - 4}" width="8" height="8" fill="var(--accent-coral)" transform="rotate(45 ${xScale(spi).toFixed(1)} ${y})" />`;
  }
  if (isNumber(model)) {
    svg += `<circle cx="${xScale(model).toFixed(1)}" cy="${y}" r="5.5" fill="var(--accent-blue)" stroke="var(--surface)" stroke-width="2" />`;
  }
  // A transparent full-width strip makes the whole row a generous tap target.
  svg += `<rect class="svg-interactive" x="0" y="${y - plot.rowHeight / 2}" width="${CHART_WIDTH}" height="${plot.rowHeight}" fill="transparent" data-chart-tip="${esc(tipHtml)}" />`;
  return svg;
}

function renderSeasonChart(rows, metric) {
  const plot = { labelWidth: 58, rightPad: 14, topPad: 24, rowHeight: 28 };
  const height = plot.topPad + rows.length * plot.rowHeight + 6;
  const scale = dumbbellScale(rows, metric);
  const plotWidth = CHART_WIDTH - plot.labelWidth - plot.rightPad;
  const xScale = (v) => plot.labelWidth + ((v - scale.low) / (scale.high - scale.low)) * plotWidth;

  let svg = `<svg viewBox="0 0 ${CHART_WIDTH} ${height}" role="img" aria-label="Seasonal ${esc(metric)} for the model and the baseline, lower is better">`;
  for (let i = 0; i <= 3; i++) {
    const value = scale.low + ((scale.high - scale.low) * i) / 3;
    const x = xScale(value).toFixed(1);
    svg += `<line x1="${x}" y1="${plot.topPad - 8}" x2="${x}" y2="${height - 4}" stroke="var(--border)" />`;
    svg += `<text x="${x}" y="10" text-anchor="middle" font-size="10" fill="var(--muted)">${value.toFixed(3)}</text>`;
  }
  rows.forEach((row, index) => {
    const y = plot.topPad + index * plot.rowHeight + plot.rowHeight / 2;
    svg += dumbbellRowSvg(row, metric, y, xScale, plot);
  });
  svg += "</svg>";

  const wrap = document.getElementById("bt-chart");
  wrap.innerHTML = svg;
  bindChartTips(wrap);
}

function renderBacktest() {
  const rows = state.data.backtest || [];
  const metric = state.activeMetric;
  const tbody = document.getElementById("backtest-tbody");
  const list = document.getElementById("backtest-list");
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="5">No backtest data available.</td></tr>';
    list.innerHTML = "<p class='panel-note'>No backtest data available.</p>";
    document.getElementById("bt-chart").innerHTML = "<p class='panel-note'>Backtest skipped.</p>";
    return;
  }
  tbody.innerHTML = rows.map((row) => tableRowHtml(row, metric)).join("");
  list.innerHTML = rows.map((row) => seasonListRowHtml(row, metric)).join("");
  renderSeasonChart(rows, metric);
}

// --- attack vs defence map -------------------------------------------------------------------

const MAP_SIZE = 340;
const MAP_PAD = { top: 24, right: 14, bottom: 30, left: 14 };

function ratingTipHtml(team) {
  const sign = (value) => (value >= 0 ? "+" : "");
  return `<strong>${esc(team.team)}</strong>ATT: ${sign(team.attack)}${team.attack.toFixed(2)} · DEF: ${sign(team.defence)}${team.defence.toFixed(2)}<br>Proj. Pts: ${team.exp_points.toFixed(1)} · Top 4: ${esc(fmtPct(team.p_top4))}`;
}

function ratingDotSvg(team, xScale, yScale, plotRight) {
  const x = xScale(team.attack);
  const y = yScale(team.defence);
  const color = team.rating >= 0 ? "var(--accent-blue)" : "var(--accent-coral)";
  const labelOnLeft = x > plotRight - 34;
  const labelX = labelOnLeft ? x - 8 : x + 8;
  const anchor = labelOnLeft ? "end" : "start";
  return `<circle class="svg-interactive" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="6.5" fill="${color}" stroke="var(--surface)" stroke-width="1.5" opacity="0.88" data-chart-tip="${esc(ratingTipHtml(team))}" />`
    + `<text x="${labelX.toFixed(1)}" y="${(y + 3).toFixed(1)}" text-anchor="${anchor}" font-size="9.5" fill="var(--ink)" pointer-events="none">${esc(clubCode(team.team))}</text>`;
}

// On a computer the ratings map is the wide plot with full club names; on a phone it is the
// square map with 3-letter codes (full names would collide in 340px).
const PHONE_WIDTH_QUERY = "(max-width: 640px)";
const WIDE_MAP = { width: 760, height: 360, top: 22, right: 40, bottom: 38, left: 50 };
const WIDE_MAP_SHORT_NAMES = [
  ["Manchester ", "Man "],
  ["Brighton and Hove Albion", "Brighton"],
  ["Wolverhampton Wanderers", "Wolves"],
  ["Tottenham Hotspur", "Spurs"],
  ["Nottingham Forest", "Nott'm Forest"],
];

function shortClubName(name) {
  return WIDE_MAP_SHORT_NAMES.reduce((shortened, [long, short]) => shortened.replace(long, short), name);
}

function wideRatingDotSvg(team, xScale, yScale) {
  const x = xScale(team.attack);
  const y = yScale(team.defence);
  const color = team.rating >= 0 ? "var(--accent-blue)" : "var(--accent-coral)";
  const signed = (value) => `${value >= 0 ? "+" : ""}${value.toFixed(2)}`;
  const tipHtml = `<strong>${esc(team.team)}</strong>ATT: ${signed(team.attack)} · DEF: ${signed(team.defence)}<br>Proj. Pts: ${team.exp_points.toFixed(1)} · Top 4: ${esc(fmtPct(team.p_top4))}`;
  return (
    `<circle class="svg-interactive" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="${color}" opacity="0.85" data-chart-tip="${esc(tipHtml)}" />` +
    `<text x="${(x + 7).toFixed(1)}" y="${(y + 3).toFixed(1)}" font-size="9.5" fill="var(--ink)" pointer-events="none">${esc(shortClubName(team.team))}</text>`
  );
}

function wideRatingsMapSvg(teams) {
  const { width, height, top, right, bottom, left } = WIDE_MAP;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const extremes = [...teams.map((t) => Math.abs(t.attack)), ...teams.map((t) => Math.abs(t.defence))];
  const maxAbs = Math.max(0.5, ...extremes) * 1.15;
  const xScale = (v) => left + ((v + maxAbs) / (2 * maxAbs)) * plotWidth;
  const yScale = (v) => top + plotHeight - ((v + maxAbs) / (2 * maxAbs)) * plotHeight;
  const centreX = xScale(0);
  const centreY = yScale(0);

  let svg = `<svg viewBox="0 0 ${width} ${height}">`;
  svg += `<line x1="${left}" y1="${centreY}" x2="${width - right}" y2="${centreY}" stroke="var(--border)" stroke-dasharray="3,3" />`;
  svg += `<line x1="${centreX}" y1="${top}" x2="${centreX}" y2="${height - bottom}" stroke="var(--border)" stroke-dasharray="3,3" />`;
  svg += `<text x="${width - right}" y="${height - 8}" text-anchor="end" font-size="10" fill="var(--muted)">Attack Strength →</text>`;
  svg += `<text x="${left}" y="${top - 6}" font-size="10" fill="var(--muted)">↑ Defence Strength</text>`;
  teams.forEach((team) => {
    svg += wideRatingDotSvg(team, xScale, yScale);
  });
  return svg + "</svg>";
}

function renderRatingsScatter() {
  const wrap = document.getElementById("ratings-chart");
  const onPhone = window.matchMedia(PHONE_WIDTH_QUERY).matches;
  wrap.classList.toggle("chart-portrait", onPhone);
  wrap.classList.toggle("chart-square", onPhone);
  if (onPhone) {
    renderSquareRatingsMap(wrap);
  } else {
    wrap.innerHTML = wideRatingsMapSvg(state.data.standings);
    bindChartTips(wrap);
  }
}

function renderSquareRatingsMap(wrap) {
  const teams = state.data.standings;
  const plotWidth = MAP_SIZE - MAP_PAD.left - MAP_PAD.right;
  const plotHeight = MAP_SIZE - MAP_PAD.top - MAP_PAD.bottom;
  const plotRight = MAP_SIZE - MAP_PAD.right;

  const extremes = [...teams.map((t) => Math.abs(t.attack)), ...teams.map((t) => Math.abs(t.defence))];
  const maxAbs = Math.max(0.5, ...extremes) * 1.15;
  const xScale = (v) => MAP_PAD.left + ((v + maxAbs) / (2 * maxAbs)) * plotWidth;
  const yScale = (v) => MAP_PAD.top + plotHeight - ((v + maxAbs) / (2 * maxAbs)) * plotHeight;
  const centreX = xScale(0);
  const centreY = yScale(0);

  let svg = `<svg viewBox="0 0 ${MAP_SIZE} ${MAP_SIZE}">`;
  svg += `<rect x="${MAP_PAD.left}" y="${MAP_PAD.top}" width="${plotWidth}" height="${plotHeight}" fill="none" stroke="var(--border)" />`;
  svg += `<line x1="${MAP_PAD.left}" y1="${centreY}" x2="${plotRight}" y2="${centreY}" stroke="var(--border)" stroke-dasharray="3,3" />`;
  svg += `<line x1="${centreX}" y1="${MAP_PAD.top}" x2="${centreX}" y2="${MAP_SIZE - MAP_PAD.bottom}" stroke="var(--border)" stroke-dasharray="3,3" />`;
  svg += `<text x="${plotRight}" y="${MAP_SIZE - 10}" text-anchor="end" font-size="10" fill="var(--muted)">Attack strength →</text>`;
  svg += `<text x="${MAP_PAD.left}" y="${MAP_PAD.top - 8}" font-size="10" fill="var(--muted)">↑ Defence strength</text>`;
  svg += `<text x="${plotRight - 6}" y="${MAP_PAD.top + 14}" text-anchor="end" font-size="9.5" font-weight="700" fill="var(--accent-blue)">STRONG BOTH</text>`;
  svg += `<text x="${MAP_PAD.left + 6}" y="${MAP_SIZE - MAP_PAD.bottom - 8}" font-size="9.5" font-weight="700" fill="var(--accent-coral)">WEAK BOTH</text>`;
  teams.forEach((team) => {
    svg += ratingDotSvg(team, xScale, yScale, plotRight);
  });
  svg += "</svg>";

  wrap.innerHTML = svg;
  bindChartTips(wrap);
}

// --- calibration (reliability) diagram --------------------------------------------------------

const CAL = { size: 340, top: 18, right: 16, bottom: 36, left: 40 };

function calibrationNote(model, spi) {
  let note = `Expected Calibration Error (ECE): plpredict ${model.ece.toFixed(4)} (${model.n_outcomes.toLocaleString()} outcome predictions)`;
  if (spi && spi.bins && spi.bins.length) {
    note += ` · 538 SPI ${spi.ece.toFixed(4)} (${spi.n_outcomes.toLocaleString()} outcome predictions)`;
  }
  return note;
}

function calibrationGridSvg(xScale, yScale) {
  let svg = "";
  for (let i = 0; i <= 4; i++) {
    const v = i * 0.25;
    const x = xScale(v).toFixed(1);
    const y = yScale(v).toFixed(1);
    svg += `<line x1="${CAL.left}" y1="${y}" x2="${CAL.size - CAL.right}" y2="${y}" stroke="var(--border)" />`;
    svg += `<line x1="${x}" y1="${CAL.top}" x2="${x}" y2="${CAL.size - CAL.bottom}" stroke="var(--border)" />`;
    svg += `<text x="${CAL.left - 6}" y="${(Number(y) + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--muted)">${Math.round(v * 100)}%</text>`;
    svg += `<text x="${x}" y="${CAL.size - CAL.bottom + 14}" text-anchor="middle" font-size="10" fill="var(--muted)">${Math.round(v * 100)}%</text>`;
  }
  svg += `<line x1="${xScale(0)}" y1="${yScale(0)}" x2="${xScale(1)}" y2="${yScale(1)}" stroke="var(--muted)" stroke-dasharray="4,4" />`;
  return svg;
}

function calibrationSeriesSvg(series, color, label, xScale, yScale, largestCount) {
  if (!series || !series.bins || !series.bins.length) return "";
  const points = series.bins
    .map((b) => `${xScale(b.mean_pred).toFixed(1)},${yScale(b.obs_freq).toFixed(1)}`)
    .join(" ");
  let svg = `<polyline fill="none" stroke="${color}" stroke-width="1.5" points="${points}" />`;
  series.bins.forEach((b) => {
    const radius = 3.5 + 6 * Math.sqrt(b.count / largestCount);
    const tipHtml = `<strong>${label}</strong>Predicted: ${(b.mean_pred * 100).toFixed(1)}%<br>Actually happened: ${(b.obs_freq * 100).toFixed(1)}%<br>Sample: ${b.count.toLocaleString()} outcomes`;
    svg += `<circle class="svg-interactive" cx="${xScale(b.mean_pred).toFixed(1)}" cy="${yScale(b.obs_freq).toFixed(1)}" r="${radius.toFixed(1)}" fill="${color}" stroke="var(--surface)" stroke-width="1.5" opacity="0.9" data-chart-tip="${esc(tipHtml)}" />`;
  });
  return svg;
}

function renderCalibration() {
  const { model, spi } = state.data.calibration || {};
  if (!model || !model.bins || !model.bins.length) {
    document.getElementById("cal-chart").innerHTML = "<p class='panel-note'>Calibration data unavailable.</p>";
    return;
  }
  document.getElementById("cal-note").textContent = calibrationNote(model, spi);

  const plotSize = CAL.size - CAL.left - CAL.right;
  const xScale = (v) => CAL.left + v * plotSize;
  const yScale = (v) => CAL.top + plotSize - v * plotSize;
  const allCounts = [...model.bins, ...(spi?.bins || [])].map((b) => b.count);
  const largestCount = Math.max(...allCounts);

  let svg = `<svg viewBox="0 0 ${CAL.size} ${CAL.size}">`;
  svg += calibrationGridSvg(xScale, yScale);
  svg += `<text x="${CAL.size - CAL.right}" y="${CAL.size - 4}" text-anchor="end" font-size="10" fill="var(--muted)">Predicted probability →</text>`;
  svg += `<text x="${CAL.left}" y="${CAL.top - 6}" font-size="10" fill="var(--muted)">↑ Actually happened</text>`;
  svg += calibrationSeriesSvg(spi, "var(--accent-coral)", "538 SPI", xScale, yScale, largestCount);
  svg += calibrationSeriesSvg(model, "var(--accent-blue)", "plpredict", xScale, yScale, largestCount);
  svg += "</svg>";

  const wrap = document.getElementById("cal-chart");
  wrap.innerHTML = svg;
  bindChartTips(wrap);
}

export function initBacktest() {
  const pills = document.querySelectorAll("#metric-pills .pill");
  pills.forEach((btn) => {
    btn.addEventListener("click", () => {
      pills.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.activeMetric = btn.dataset.metric;
      renderBacktest();
    });
  });
  renderBacktest();
  renderRatingsScatter();
  renderCalibration();
  // Redraw the ratings map when the window crosses the phone/computer breakpoint (rotating, resizing).
  window.matchMedia(PHONE_WIDTH_QUERY).addEventListener("change", renderRatingsScatter);
}
