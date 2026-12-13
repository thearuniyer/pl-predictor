// The floating tooltip used by [data-tip] elements and by the SVG charts.

export function showTooltip(event, html) {
  const tip = document.getElementById("chart-tooltip");
  tip.innerHTML = html; // html is built from escaped values by the caller
  tip.hidden = false;
  positionTooltip(event);
}

export function positionTooltip(event) {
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

export function hideTooltip() {
  document.getElementById("chart-tooltip").hidden = true;
}

export function initDataTips() {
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

export function bindChartTips(container) {
  container.querySelectorAll("[data-chart-tip]").forEach((el) => {
    el.addEventListener("mouseenter", (e) => showTooltip(e, el.dataset.chartTip));
    el.addEventListener("mouseleave", hideTooltip);
  });
}
