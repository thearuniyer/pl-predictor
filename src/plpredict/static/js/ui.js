// Page chrome: dark-mode toggle and tab switching.

function savedTheme() {
  try {
    return localStorage.getItem("plpredict-theme") || "light";
  } catch (err) {
    return "light"; // storage can be blocked (private windows, strict settings)
  }
}

function saveTheme(theme) {
  try {
    localStorage.setItem("plpredict-theme", theme);
  } catch (err) {
    // not persisting the choice is fine
  }
}

export function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  document.getElementById("theme-icon").textContent = theme === "dark" ? "☀" : "☾";
  document.getElementById("theme-label").textContent = theme === "dark" ? "Light" : "Dark";
}

export function initTheme() {
  applyTheme(savedTheme());
  document.getElementById("theme-toggle").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    applyTheme(next);
    saveTheme(next);
  });
}

export function initTabs() {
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
