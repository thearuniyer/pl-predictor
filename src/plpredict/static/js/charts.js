// Backtest & Ratings tab: backtest table + bar chart, attack/defence scatter, calibration plot.
// The charts are hand-built SVG strings, so every value from data.json goes through esc().
import { state } from "./state.js";
import { esc, fmtPct } from "./util.js";
import { bindChartTips } from "./tooltips.js";

const MODEL = "plpredict model";
const CLIMATOLOGY = "climatology baseline";
const SPI = "538 SPI (archived)";

function renderBacktest() {
  const bt = state.data.backtest || [];
  const metric = state.activeMetric;
  const tbody = document.getElementById("backtest-tbody");
  if (!bt.length) {
    tbody.innerHTML = '<tr><td colspan="5">No backtest data available.</td></tr>';
    document.getElementById("bt-chart").innerHTML = "<p class='panel-note'>Backtest skipped.</p>";
    return;
  }

  tbody.innerHTML = bt
    .map((row) => {
      const m = row.models[MODEL]?.[metric];
      const c = row.models[CLIMATOLOGY]?.[metric];
      const s = row.models[SPI]?.[metric];
      const vals = [m, c, s].filter((v) => typeof v === "number");
      const best = Math.min(...vals);
      return `
        <tr>
          <td><strong>${esc(row.label)}</strong></td>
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
    [MODEL, CLIMATOLOGY, SPI].map((k) => r.models[k]?.[metric]).filter((v) => typeof v === "number")
  );
  const yMin = Math.max(0, Math.min(...allVals) * 0.9);
  const yMax = Math.max(...allVals) * 1.05;
  const yScale = (v) => pad.t + plotH - ((v - yMin) / (yMax - yMin || 1)) * plotH;

  const groupW = plotW / bt.length;
  const barW = Math.max(4, Math.min(12, groupW / 4.2));
  const series = [
    { key: MODEL, color: "var(--accent-blue)" },
    { key: CLIMATOLOGY, color: "var(--accent-gray)" },
    { key: SPI, color: "var(--accent-coral)" },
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
    const mVal = row.models[MODEL]?.[metric];
    const cVal = row.models[CLIMATOLOGY]?.[metric];
    const sVal = row.models[SPI]?.[metric];
    const tipHtml = `<strong>${esc(row.label)} (${row.n} matches)</strong>`
      + (mVal !== undefined ? `plpredict: ${mVal.toFixed(4)}<br>` : "")
      + (cVal !== undefined ? `Climatology: ${cVal.toFixed(4)}<br>` : "")
      + (sVal !== undefined ? `538 SPI: ${sVal.toFixed(4)}` : "");
    series.forEach((s, si) => {
      const val = row.models[s.key]?.[metric];
      if (typeof val !== "number") return;
      const x = gx + (si - 1) * (barW + 2) - barW / 2;
      const y = yScale(val);
      const h = Math.max(1, pad.t + plotH - y);
      svg += `<rect class="svg-interactive" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW}" height="${h.toFixed(1)}" fill="${s.color}" rx="1" opacity="0.88" data-chart-tip="${esc(tipHtml)}" />`;
    });
    svg += `<text x="${gx}" y="${H - 12}" text-anchor="middle" font-size="10" fill="var(--muted)">${esc(row.label.slice(0, 4))}</text>`;
  });
  svg += "</svg>";
  const wrap = document.getElementById("bt-chart");
  wrap.innerHTML = svg;
  bindChartTips(wrap);
}

function renderRatingsScatter() {
  const teams = state.data.standings;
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
    const tipHtml = `<strong>${esc(t.team)}</strong>ATT: ${t.attack >= 0 ? "+" : ""}${t.attack.toFixed(2)} · DEF: ${t.defence >= 0 ? "+" : ""}${t.defence.toFixed(2)}<br>Proj. Pts: ${t.exp_points.toFixed(1)} · Top 4: ${esc(fmtPct(t.p_top4))}`;
    svg += `<circle class="svg-interactive" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="${color}" opacity="0.85" data-chart-tip="${esc(tipHtml)}" />`;
    svg += `<text x="${(x + 7).toFixed(1)}" y="${(y + 3).toFixed(1)}" font-size="9.5" fill="var(--ink)" pointer-events="none">${esc(short)}</text>`;
  });
  svg += "</svg>";
  const wrap = document.getElementById("ratings-chart");
  wrap.innerHTML = svg;
  bindChartTips(wrap);
}

function renderCalibration() {
  const cal = state.data.calibration || {};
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
      svg += `<circle class="svg-interactive" cx="${cx}" cy="${cy}" r="5" fill="${color}" opacity="0.9" data-chart-tip="${esc(tipHtml)}" />`;
    });
  };

  drawSeries(s, "var(--accent-coral)", "538 SPI");
  drawSeries(m, "var(--accent-blue)", "plpredict");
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
}
