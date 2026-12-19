/* Same published API for browser users and integrations. No GUI-side writes. */
(() => {
  "use strict";
  const config = JSON.parse(document.getElementById("labware-api-config").textContent);
  if (!config.openapi_path || !config.labware_api_base || !config.lab_actions_api_base || !config.printing_api_base) throw new Error("Explicit Bloom API paths are required");
  const text = (tag, value, className) => {
    const element = document.createElement(tag); element.textContent = value;
    if (className) element.className = className;
    return element;
  };
  async function request(path, {method = "GET", body} = {}) {
    const response = await fetch(path, {method, credentials: "same-origin", headers: {Accept: "application/json", ...(body === undefined ? {} : {"Content-Type": "application/json"})}, ...(body === undefined ? {} : {body: JSON.stringify(body)})});
    if (!response.headers.get("content-type")?.includes("application/json")) throw new Error("Bloom API did not return JSON. Sign in or check the published API route.");
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail ?? result, null, 2));
    return result;
  }
  function objectLink(euid, label = euid) {
    const link = text("a", label); link.href = "/objects/" + encodeURIComponent(euid); return link;
  }
  function actionLink(action, euid, label, extra = {}) {
    const params = new URLSearchParams({action, ...(euid ? {euid} : {}), ...extra});
    const link = text("a", label, "btn btn-outline"); link.href = "/lab-actions?" + params; return link;
  }
  function recordLinks(result) {
    const found = new Map();
    function visit(value) {
      if (Array.isArray(value)) { value.forEach(visit); return; }
      if (!value || typeof value !== "object") return;
      if (typeof value.euid === "string" && (value.record_type || value.category)) found.set(value.euid, value.name || value.euid);
      Object.values(value).forEach(visit);
    }
    visit(result);
    const links = text("div", "", "labware-buttons");
    found.forEach((name, euid) => links.append(objectLink(euid, name + " · " + euid)));
    return links;
  }
  function showResult(container, value, message) {
    container.replaceChildren();
    if (message) container.append(text("p", message, "labware-success"));
    container.append(recordLinks(value), text("pre", JSON.stringify(value, null, 2), "labware-json"));
  }
  function showError(container, error) { container.replaceChildren(text("p", error.message, "labware-error")); }
  const coordinates = item => [item.category, item.type, item.subtype, item.version].join("/");
  window.BloomAPI = {config, request, text, objectLink, actionLink, showResult, showError, coordinates};
})();
