// Serve this file from the application's own origin before its preference consumer.
(() => {
  "use strict";
  if (window.DayhoffTypography) return;

  const root = document.documentElement;
  const printMedia = window.matchMedia("print");
  let beforePrint = false;
  let accountOffset = 0;
  let displayedOffset = 0;
  let signedIn = false;
  let preferenceRevision = 0;
  let pendingRead = null;

  function render() {
    const next = beforePrint || printMedia.matches ? 0 : accountOffset;
    if (next === displayedOffset) return;
    displayedOffset = next;
    if (next === 0) {
      root.style.removeProperty("--dayhoff-font-offset");
    } else {
      root.style.setProperty("--dayhoff-font-offset", next + "px");
    }
    document.dispatchEvent(new CustomEvent("dayhoff:typography", {
      detail: { font_size_offset_px: next }
    }));
  }

  function clear() {
    accountOffset = 0;
    render();
  }

  function applyPreferences(preferences) {
    preferenceRevision += 1;
    if (!preferences || typeof preferences !== "object" || Array.isArray(preferences)) {
      clear();
      throw new TypeError("Expected the signed-in account's preferences object");
    }
    const offset = Object.hasOwn(preferences, "font_size_offset_px")
      ? preferences.font_size_offset_px : 0;
    if (!Number.isSafeInteger(offset)) {
      clear();
      throw new TypeError("font_size_offset_px must be an integer");
    }
    signedIn = true;
    accountOffset = offset;
    render();
    return accountOffset;
  }

  // Ursa uses its published v3 route. Other services use their own v1 route.
  async function readPreferences(revision) {
    const path = root.dataset.dayhoffPreferencesPath ?? "/api/v1/me/preferences";
    if (path !== "/api/v1/me/preferences" && path !== "/api/v3/me/preferences") {
      clear();
      throw new Error("Expected the service's same-origin account preferences route");
    }
    try {
      const response = await fetch(path, {
        headers: { Accept: "application/json" }, credentials: "same-origin",
        cache: "no-store", redirect: "error"
      });
      if (!response.ok) throw new Error("Account preferences returned HTTP " + response.status);
      const payload = await response.json();
      // A successful settings write or a newer handoff owns subsequent rendering.
      if (revision === preferenceRevision) applyPreferences(payload.preferences);
      return accountOffset;
    } catch (error) {
      if (revision === preferenceRevision) clear();
      throw error;
    }
  }

  function refresh() {
    if (pendingRead === null) {
      pendingRead = readPreferences(preferenceRevision).finally(() => { pendingRead = null; });
    }
    return pendingRead;
  }

  function refreshSignedInPage() {
    if (signedIn && document.visibilityState === "visible") {
      refresh().catch(error => console.error("Dayhoff could not load this account's typography", error));
    }
  }

  // Renderers pass their original numeric sizes, including any native display scale.
  function pixels(basePx) {
    if (!Number.isFinite(basePx)) throw new TypeError("Expected a numeric CSS-pixel base size");
    return Math.max(0, basePx + displayedOffset);
  }

  window.DayhoffTypography = Object.freeze({ applyPreferences, refresh, pixels });
  document.addEventListener("visibilitychange", refreshSignedInPage);
  window.addEventListener("pageshow", event => { if (event.persisted) refreshSignedInPage(); });
  window.addEventListener("beforeprint", () => { beforePrint = true; render(); });
  window.addEventListener("afterprint", () => { beforePrint = false; render(); });
  printMedia.addEventListener("change", render);

  // A server-rendered authenticated shell may supply its already verified value.
  const initial = root.dataset.dayhoffFontOffset;
  if (initial !== undefined) {
    if (!/^-?(0|[1-9]\d*)$/.test(initial)) {
      throw new TypeError("data-dayhoff-font-offset must contain an integer");
    }
    applyPreferences({ font_size_offset_px: Number(initial) });
  }
})();
