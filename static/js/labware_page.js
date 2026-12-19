(() => {
  "use strict";
  const config = JSON.parse(document.getElementById("labware-page-config").textContent);
  if (!config.labware_api_path || !config.native_saved_api_base || !config.owner_origin) throw new Error("Explicit labware page API configuration is required");
  const status = document.getElementById("labware-status");
  let viewer = null, saved = null;
  function showLoadState({phase, message}) {
    const pane = document.getElementById("graph-pane"), notice = document.getElementById("labware-load-status");
    pane.setAttribute("aria-busy", String(phase === "loading"));
    notice.hidden = phase === "loaded"; notice.textContent = message || "";
    if (message) status.textContent = message;
    pane.scrollIntoView({behavior: "auto", block: "start"});
  }
  function specification() {
    if (!document.getElementById("labware-navigation").reportValidity()) throw new Error("Supply a root EUID and supported traversal bounds");
    return {start_euid: document.getElementById("start-euid").value.trim(), depth: Number(document.getElementById("depth").value), max_nodes: Number(document.getElementById("max-nodes").value)};
  }
  function display(payload, definition, savedState, localPresentation = undefined) {
    if (payload.contract !== "bloom.labware/v2") throw new Error("The selected query did not return Bloom labware/v2");
    if (viewer) viewer.destroy();
    document.getElementById("cy").replaceChildren();
    viewer = window.BloomLabwareView.render({container: document.getElementById("cy"), playbackContainer: document.getElementById("labware-playback-host"), controlsBefore: document.getElementById("labware-options-anchor"), detailContainer: document.getElementById("node-info-content"), payload, ownerOrigin: config.owner_origin, savedDefinition: definition, labwarePresentation: localPresentation === undefined ? savedState?.view?.properties.labware_presentation : localPresentation,
      onLabwarePresentationChange: (presentation, currentDefinition) => { display(payload, currentDefinition, savedState, presentation); saved?.markDirty(); },
      manifestPath: euid => "/api/v1/labware/pools/" + encodeURIComponent(euid) + "/manifest", onPresentationChange: () => saved?.markDirty()});
    document.getElementById("start-euid").value = payload.meta.start_euid;
    if (savedState) {
      document.getElementById("depth").value = savedState.query.properties.definition.specification.depth;
      document.getElementById("max-nodes").value = savedState.query.properties.definition.specification.max_nodes;
    }
    const url = new URL(location.href); url.searchParams.set("start_euid", payload.meta.start_euid); url.searchParams.set("layout", "labware");
    if (savedState?.view) url.searchParams.set("view_euid", savedState.view.euid); else url.searchParams.delete("view_euid");
    history.replaceState({}, "", url);
    status.textContent = payload.elements.nodes.length + " native objects · " + payload.elements.edges.length + " lineage edges · " + payload.changes.length + " recorded changes";
  }
  async function load() {
    try {
      const spec = specification(), url = new URL(config.labware_api_path, config.owner_origin);
      Object.entries(spec).forEach(([name, value]) => url.searchParams.set(name, String(value)));
      status.textContent = "Loading recorded relationships…";
      const response = await fetch(url, {credentials: "same-origin", headers: {Accept: "application/json"}});
      if (!response.headers.get("content-type")?.includes("application/json")) throw new Error("Projection API did not return JSON; sign in or check its configured route");
      const payload = await response.json(); if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail));
      display(payload, null, null);
    } catch (error) { status.textContent = error.message; }
  }
  saved = window.NativeGraphSavedViews.mount({container: document.getElementById("labware-saved"), apiBase: config.native_saved_api_base, executor: "bloom.labware/v2", getSpecification: specification, getPresentation: () => viewer?.getDefinition(), getLabwarePresentation: () => viewer?.getLabwarePresentation(), onLoad: display, onLoadState: showLoadState});
  document.getElementById("labware-navigation").addEventListener("submit", event => { event.preventDefault(); load(); });
  const params = new URLSearchParams(location.search);
  if (params.has("view_euid")) saved.loadView(params.get("view_euid"));
  else if (params.has("query_euid")) saved.loadQuery(params.get("query_euid"));
  else if (document.getElementById("start-euid").value.trim()) load();
})();
