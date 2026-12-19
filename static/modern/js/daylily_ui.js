(function () {
  const themes = ["original", "light", "dark", "ssf", "viridis", "viridis-dark"];
  const themeLabels = { ssf: "Coast", viridis: "Viridis", "viridis-dark": "Viridis Dark" };
  const globalStorageKey = "daylily.ui.theme";
  const modeStoragePrefix = "daylily.ui.theme.mode.";
  const serviceStoragePrefix = "daylily.ui.theme.service.";
  const defaultTheme = "dark";

  const service = document.documentElement.dataset.daylilyService || "bloom";

  function validTheme(theme) {
    return themes.includes(theme);
  }

  function serviceModeKey() {
    return `${modeStoragePrefix}${service}`;
  }

  function serviceThemeKey() {
    return `${serviceStoragePrefix}${service}`;
  }

  function isGlobalThemeMode() {
    return window.localStorage.getItem(serviceModeKey()) !== "service";
  }

  function currentTheme() {
    if (!isGlobalThemeMode()) {
      const serviceTheme = window.localStorage.getItem(serviceThemeKey());
      if (validTheme(serviceTheme)) return serviceTheme;
    }
    const globalTheme = window.localStorage.getItem(globalStorageKey);
    return validTheme(globalTheme) ? globalTheme : defaultTheme;
  }

  function applyTheme(theme, options = {}) {
    const value = validTheme(theme) ? theme : defaultTheme;
    document.documentElement.dataset.theme = value;
    if (options.persist !== false) {
      if (isGlobalThemeMode()) {
        window.localStorage.setItem(globalStorageKey, value);
      } else {
        window.localStorage.setItem(serviceThemeKey(), value);
      }
    }
    return value;
  }

  function setThemeMode(globalMode) {
    window.localStorage.setItem(serviceModeKey(), globalMode ? "global" : "service");
  }

  async function syncThemeFromBroker(select, globalCheckbox) {
    const response = await fetch("/api/v1/me/preferences", { credentials: "same-origin" });
    if (!response.ok) return;
    const payload = await response.json();
    const preferences = (payload && payload.preferences) || {};
    DayhoffTypography.applyPreferences(preferences);
    const serviceThemes = preferences.service_themes || preferences.theme_by_service || {};
    const theme = isGlobalThemeMode() ? preferences.theme : serviceThemes[service];
    if (!validTheme(theme)) return;
    applyTheme(theme, { persist: false });
    if (isGlobalThemeMode()) {
      window.localStorage.setItem(globalStorageKey, theme);
    } else {
      window.localStorage.setItem(serviceThemeKey(), theme);
    }
    if (select) select.value = theme;
    if (globalCheckbox) globalCheckbox.checked = isGlobalThemeMode();
    if (globalCheckbox) globalCheckbox.checked = isGlobalThemeMode();
  }

  async function persistThemeToBroker(theme) {
    const body = isGlobalThemeMode() ? { theme } : { service_themes: { [service]: theme } };
    await fetch("/api/v1/me/preferences", {
      method: "PUT",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  function apiForPage() {
    if (location.pathname === "/lab-actions") return "Each form displays its published POST endpoint and exact JSON request.\nOpenAPI: /openapi.json\nInteractive API: /docs";
    if (location.pathname.startsWith("/objects/")) return "GET /api/v1/labware/objects/" + location.pathname.slice("/objects/".length);
    if (location.pathname === "/dindex2") return "GET /api/v1/labware/graph\nSaved queries: /tapdb/api/saved-queries\nIndependent views: /tapdb/api/dag-views";
    return "Catalog: GET /api/v1/labware/catalog\nExact instances: GET /api/v1/labware/instances?template_code=category/type/subtype/version\nPosition: GET /api/v1/labware/positions/{parent_euid}?row=B&column=01\nInteractive API: /docs";
  }

  function initThemeControl() {
    const wrap = document.createElement("div");
    wrap.className = "daylily-theme-control";

    const label = document.createElement("label");
    label.textContent = "Theme";
    const select = document.createElement("select");
    for (const theme of themes) select.appendChild(new Option(themeLabels[theme] || theme, theme));
    select.value = currentTheme();
    label.appendChild(select);

    const modeLabel = document.createElement("label");
    modeLabel.className = "daylily-theme-global";
    const globalCheckbox = document.createElement("input");
    globalCheckbox.type = "checkbox";
    globalCheckbox.checked = isGlobalThemeMode();
    modeLabel.append(globalCheckbox, document.createTextNode("Global"));

    select.addEventListener("change", () => {
      applyTheme(select.value);
      persistThemeToBroker(select.value).catch(() => {});
    });
    globalCheckbox.addEventListener("change", () => {
      setThemeMode(globalCheckbox.checked);
      select.value = currentTheme();
      applyTheme(select.value);
      persistThemeToBroker(select.value).catch(() => {});
    });

    wrap.append(label, modeLabel);
    document.body.appendChild(wrap);
    syncThemeFromBroker(select, globalCheckbox).catch(() => {});
  }

  function initActionHelp() {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "daylily-action-help-button";
    button.setAttribute("aria-expanded", "false");
    button.textContent = "?";
    const panel = document.createElement("aside");
    panel.className = "daylily-action-help-panel";
    panel.hidden = true;
    panel.innerHTML = '<strong>Published API</strong><pre></pre><button type="button">Copy</button>';
    const output = panel.querySelector("pre");
    const copy = panel.querySelector("button");
    function refresh() {
      output.textContent = apiForPage();
    }
    button.addEventListener("click", () => {
      panel.hidden = !panel.hidden;
      button.setAttribute("aria-expanded", String(!panel.hidden));
      refresh();
    });
    copy.addEventListener("click", () => navigator.clipboard?.writeText(output.textContent || ""));
    document.body.append(button, panel);
  }

  applyTheme(currentTheme());
  document.addEventListener("DOMContentLoaded", () => {
    initThemeControl();
    initActionHelp();
  });
})();
