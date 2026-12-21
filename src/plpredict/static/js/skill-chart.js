// "Edge over the baseline" line chart for the Track Record tab.
// The chart is a hand-built SVG string; values come from our own numeric series.

const W = 340;
const H = 170;
const PAD = { top: 16, right: 46, bottom: 36, left: 36 };

function niceStep(range) {
  if (range <= 12) return 2;
  if (range <= 30) return 5;
  return 10;
}

function axisBounds(values) {
  const lowest = Math.min(0, ...values);
  const highest = Math.max(0, ...values);
  const step = niceStep(highest - lowest);
  return {
    step,
    low: Math.floor(lowest / step) * step,
    high: Math.ceil(highest / step) * step,
  };
}

function formatPercent(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(1)}%`;
}

function gridLines(bounds, yScale) {
  let svg = "";
  for (let tick = bounds.low; tick <= bounds.high; tick += bounds.step) {
    const y = yScale(tick).toFixed(1);
    const isZeroLine = tick === 0;
    const stroke = isZeroLine ? "var(--border-strong)" : "var(--border)";
    svg += `<line x1="${PAD.left}" y1="${y}" x2="${W - PAD.right}" y2="${y}" stroke="${stroke}" />`;
    svg += `<text x="${PAD.left - 6}" y="${(Number(y) + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--muted)">${tick}%</text>`;
  }
  return svg;
}

export function skillChartSvg(series) {
  const values = series.map((point) => point.pct);
  const bounds = axisBounds(values);
  const firstMatch = series[0].n;
  const lastMatch = series[series.length - 1].n;
  const plotWidth = W - PAD.left - PAD.right;
  const plotHeight = H - PAD.top - PAD.bottom;

  const xScale = (n) => PAD.left + ((n - firstMatch) / Math.max(1, lastMatch - firstMatch)) * plotWidth;
  const yScale = (v) => PAD.top + plotHeight - ((v - bounds.low) / (bounds.high - bounds.low)) * plotHeight;

  const line = series.map((p) => `${xScale(p.n).toFixed(1)},${yScale(p.pct).toFixed(1)}`).join(" ");
  const zeroY = yScale(0).toFixed(1);
  const area = `${line} ${xScale(lastMatch).toFixed(1)},${zeroY} ${xScale(firstMatch).toFixed(1)},${zeroY}`;
  const last = series[series.length - 1];
  const endX = xScale(last.n).toFixed(1);
  const endY = yScale(last.pct).toFixed(1);

  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="The model's running edge over the baseline, now ${formatPercent(last.pct)}">
    ${gridLines(bounds, yScale)}
    <polygon points="${area}" fill="var(--accent-blue)" fill-opacity="0.12" />
    <polyline points="${line}" fill="none" stroke="var(--accent-blue)" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" />
    <circle cx="${endX}" cy="${endY}" r="4.5" fill="var(--accent-blue)" stroke="var(--surface)" stroke-width="2" />
    <text x="${PAD.left}" y="${H - 10}" font-size="10" fill="var(--muted)">${firstMatch}</text>
    <text x="${(PAD.left + plotWidth / 2).toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="10" fill="var(--muted)">matches scored</text>
    <text x="${W - PAD.right}" y="${H - 10}" text-anchor="end" font-size="10" fill="var(--muted)">${lastMatch}</text>
  </svg>`;
}

export { formatPercent };
