// Small helpers shared by every module.

// Escape text before it goes into an HTML string (innerHTML) or an attribute value.
// Anything that comes from data.json (club names, dates, labels) must pass through this.
export function esc(value) {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function fmtPct(p) {
  const pct = p * 100;
  if (pct <= 0) return "—";
  if (pct < 1) return "<1%";
  if (pct > 99 && pct < 100) return ">99%";
  if (pct >= 99.95) return "100%";
  return `${Math.round(pct)}%`;
}

export function heatStyle(p, rgbVar) {
  if (p <= 0) return "";
  const alpha = Math.min(0.65, 0.08 + Math.pow(p, 0.7) * 0.58);
  return `background-color: rgba(var(${rgbVar}), ${alpha.toFixed(3)})`;
}

// Fill a <select> with club names (used by the fixtures and track-record filters).
export function fillClubSelect(select, clubs) {
  clubs.forEach((club) => {
    const opt = document.createElement("option");
    opt.value = club;
    opt.textContent = club;
    select.appendChild(opt);
  });
}

// The stacked Home / Draw / Away probability bar used on fixtures and track-record rows.
// `actual` ("H", "D" or "A") outlines the slice of what really happened.
export function probBarHtml(pHome, pDraw, actual = "") {
  const ph = Math.round(pHome * 100);
  const pd = Math.round(pDraw * 100);
  const pa = Math.max(0, 100 - ph - pd);
  const outline = (code) => (actual === code ? " is-actual" : "");
  return `
      <div class="prob-bar">
        <div class="prob-h${outline("H")}" style="width:${ph}%">${ph >= 12 ? ph + "%" : ""}</div>
        <div class="prob-d${outline("D")}" style="width:${pd}%">${pd >= 12 ? pd + "%" : ""}</div>
        <div class="prob-a${outline("A")}" style="width:${pa}%">${pa >= 12 ? pa + "%" : ""}</div>
      </div>`;
}

// Three-letter club codes for charts too small for full names.
const CLUB_CODES = {
  Arsenal: "ARS", "Aston Villa": "AVL", "AFC Bournemouth": "BOU", Brentford: "BRE",
  "Brighton and Hove Albion": "BHA", Burnley: "BUR", "Cardiff City": "CAR", Chelsea: "CHE",
  "Coventry City": "COV", "Crystal Palace": "CRY", Everton: "EVE", Fulham: "FUL",
  "Huddersfield Town": "HUD", "Hull City": "HUL", "Ipswich Town": "IPS", "Leeds United": "LEE",
  "Leicester City": "LEI", Liverpool: "LIV", "Luton Town": "LUT", "Manchester City": "MCI",
  "Manchester United": "MUN", Middlesbrough: "MID", "Newcastle United": "NEW",
  "Norwich City": "NOR", "Nottingham Forest": "NFO", "Sheffield United": "SHU",
  Southampton: "SOU", "Stoke City": "STK", Sunderland: "SUN", "Swansea City": "SWA",
  "Tottenham Hotspur": "TOT", Watford: "WAT", "West Bromwich Albion": "WBA",
  "West Ham United": "WHU", "Wolverhampton Wanderers": "WOL",
};

export function clubCode(name) {
  return CLUB_CODES[name] || name.slice(0, 3).toUpperCase();
}
