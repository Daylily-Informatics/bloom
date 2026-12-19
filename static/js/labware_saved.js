/* Explicit native saved-query/view operations shared by Bloom and Kahlo. */
(() => {
  "use strict";
  function mount({container, apiBase, executor, getSpecification, getPresentation, getLabwarePresentation, onLoad, onLoadState}) {
    if (!apiBase || !executor) throw new Error("Explicit native saved API path and executor are required");
    let query = null, view = null, foregroundStarted = false;
    const queries = new Map(), views = new Map();
    container.innerHTML = '<h3>Saved query and independent view</h3><p>The query selects records. The view saves presentation. Changes are saved only with the buttons below.</p><label>Name <input data-save="name" type="text"></label><label>Description <input data-save="description" type="text"></label><div><label>Queries <select data-save="queries"><option value="">Choose a query</option></select></label><button data-save="load-query">Load query</button><button data-save="save-query">Save query</button><button data-save="query-variant">Create query variant</button></div><div><label>Views <select data-save="views"><option value="">Choose a view</option></select></label><button data-save="load-view">Load view</button><button data-save="save-view">Save view</button><button data-save="view-variant">Create view variant</button></div><button data-save="new">New query/view</button><button data-save="refresh">Refresh lists</button><button data-save="more-queries" hidden>More queries</button><button data-save="more-views" hidden>More views</button><div data-save="status" role="status" style="white-space:pre-wrap;overflow-wrap:anywhere"></div>';
    const q = name => container.querySelector('[data-save="' + name + '"]');
    const status = message => { q("status").textContent = message; };
    const endpoint = (kind, euid = "") => apiBase + (kind === "query" ? "/saved-queries" : "/dag-views") + (euid ? "/" + encodeURIComponent(euid) : "");
    async function request(path, method = "GET", body) {
      const response = await fetch(path, {method, credentials: "same-origin", headers: {Accept: "application/json", ...(body ? {"Content-Type": "application/json"} : {})}, ...(body ? {body: JSON.stringify(body)} : {})});
      if (!response.headers.get("content-type")?.includes("application/json")) throw new Error("Native saved API did not return JSON; sign in or check the configured mount");
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail || result));
      return result;
    }
    const boundQuery = item => {
      const links = item.relationships.filter(edge => edge.relationship_type === "saved_view_of_query");
      if (links.length !== 1) throw new Error("View must have exactly one native saved-query binding");
      return links[0].parent_euid;
    };
    function remember(kind, item) {
      const records = kind === "query" ? queries : views, select = q(kind === "query" ? "queries" : "views");
      records.set(item.euid, item);
      let option = [...select.options].find(option => option.value === item.euid);
      if (!option) { option = document.createElement("option"); option.value = item.euid; select.append(option); }
      option.textContent = item.name + " · " + item.euid;
      return item;
    }
    function state() {
      q("save-query").disabled = Boolean(query && !query.can_edit);
      q("query-variant").disabled = !query;
      q("save-view").disabled = !query || Boolean(view && !view.can_edit);
      q("view-variant").disabled = !view;
      q("queries").value = query ? query.euid : ""; q("views").value = view ? view.euid : "";
    }
    async function list(kind, cursor = 0) {
      const data = await request(endpoint(kind) + "?limit=100&after_uid=" + cursor);
      data.items.forEach(item => remember(kind, item));
      const more = q(kind === "query" ? "more-queries" : "more-views");
      more.hidden = data.page.next_after_uid === null; more.dataset.cursor = String(data.page.next_after_uid);
    }
    async function guarded(callback) {
      foregroundStarted = true;
      try { status("Working through the native API…"); await callback(); state(); }
      catch (error) { state(); status(error.message + (query ? "\nQuery: " + query.euid : "") + (view ? "\nView: " + view.euid : "")); }
    }
    function fields(definition) { return {name: q("name").value, description: q("description").value, definition}; }
    function displayFields(item) { q("name").value = item.name; q("description").value = item.properties.description; }
    async function loadGraph(kind, euid, callback) {
      const message = "Loading saved " + kind + " " + euid + "… The DAG will appear here automatically.";
      status(message); onLoadState?.({phase: "loading", message});
      try { await callback(); onLoadState?.({phase: "loaded"}); }
      catch (error) { onLoadState?.({phase: "error", message: "Unable to load saved DAG: " + error.message}); throw error; }
    }
    async function loadQuery(euid) {
      return loadGraph("query", euid, async () => {
        query = remember("query", await request(endpoint("query", euid))); view = null;
        const result = await request(endpoint("query", euid) + "/run", "POST", {expected_revision: query.record_revision, parameters: {}});
        displayFields(query); await onLoad(result.result, null, {query, view}); status("Loaded query " + query.euid + " at revision " + query.record_revision);
      });
    }
    async function loadView(euid) {
      return loadGraph("view", euid, async () => {
        view = remember("view", await request(endpoint("view", euid)));
        query = remember("query", await request(endpoint("query", boundQuery(view))));
        const result = await request(endpoint("view", euid) + "/run", "POST", {expected_revision: view.record_revision, expected_query_revision: query.record_revision, parameters: {}});
        view = remember("view", result.view); displayFields(view);
        await onLoad(result.query.result, view.properties.definition, {query, view});
        status("Loaded view " + view.euid + " at revision " + view.record_revision + "\nQuery " + query.euid + " at revision " + query.record_revision);
      });
    }
    q("load-query").onclick = () => guarded(async () => { if (!q("queries").value) throw new Error("Choose a saved query"); await loadQuery(q("queries").value); });
    q("load-view").onclick = () => guarded(async () => { if (!q("views").value) throw new Error("Choose a saved view"); await loadView(q("views").value); });
    q("save-query").onclick = () => guarded(async () => {
      const body = fields({contract: "tapdb.saved-query-definition/v1", executor, specification: getSpecification()});
      query = remember("query", await request(endpoint("query", query ? query.euid : ""), query ? "PUT" : "POST", {...body, ...(query ? {expected_revision: query.record_revision} : {})}));
      status("Saved query " + query.euid + " at revision " + query.record_revision);
    });
    q("query-variant").onclick = () => guarded(async () => {
      if (!query) throw new Error("Load a query before creating a variant");
      query = remember("query", await request(endpoint("query", query.euid) + "/variants", "POST", {...fields({contract: "tapdb.saved-query-definition/v1", executor, specification: getSpecification()}), expected_revision: query.record_revision}));
      view = null; status("Created query variant " + query.euid);
    });
    async function bindSelected() {
      const links = view.relationships.filter(edge => edge.relationship_type === "saved_view_of_query");
      if (links.length === 1 && links[0].parent_euid === query.euid) return;
      view = remember("view", await request(endpoint("view", view.euid) + "/query", "PUT", {expected_revision: view.record_revision, query_euid: query.euid, expected_query_revision: query.record_revision}));
    }
    async function saveLabwarePresentation() {
      if (!getLabwarePresentation) return;
      view = remember("view", await request(endpoint("view", view.euid) + "/labware-presentation", "PUT",
        {expected_revision: view.record_revision, presentation: getLabwarePresentation()}));
    }
    q("save-view").onclick = () => guarded(async () => {
      if (!query) throw new Error("Save or load a query before saving its view");
      const definition = getPresentation(); if (!definition) throw new Error("Load a graph before saving presentation");
      view = remember("view", await request(endpoint("view", view ? view.euid : ""), view ? "PUT" : "POST", {...fields(definition), ...(view ? {expected_revision: view.record_revision} : {})}));
      await bindSelected(); await saveLabwarePresentation(); status("Saved view " + view.euid + " at revision " + view.record_revision + "\nBound by native lineage to query " + query.euid);
    });
    q("view-variant").onclick = () => guarded(async () => {
      if (!view || !query) throw new Error("Load a view before creating a variant");
      const definition = getPresentation(); if (!definition) throw new Error("Load a graph before saving a presentation variant");
      view = remember("view", await request(endpoint("view", view.euid) + "/variants", "POST", {...fields(definition), expected_revision: view.record_revision}));
      await bindSelected(); await saveLabwarePresentation(); status("Created independently owned view variant " + view.euid);
    });
    q("new").onclick = () => { query = null; view = null; q("name").value = ""; q("description").value = ""; state(); status("New unsaved query and presentation"); };
    q("refresh").onclick = () => guarded(async () => { await Promise.all([list("query"), list("view")]); status("Native saved definitions loaded"); });
    q("more-queries").onclick = () => guarded(() => list("query", Number(q("more-queries").dataset.cursor)));
    q("more-views").onclick = () => guarded(() => list("view", Number(q("more-views").dataset.cursor)));
    state();
    const listStatus = document.createElement("div"); listStatus.setAttribute("role", "status"); container.append(listStatus);
    Promise.all([list("query"), list("view")]).then(() => {
      state(); if (!foregroundStarted) status("Choose a saved definition or enter a new name");
    }).catch(error => { listStatus.textContent = "Saved definition list failed: " + error.message; });
    return {loadView: euid => guarded(() => loadView(euid)), loadQuery: euid => guarded(() => loadQuery(euid)), markDirty() { status("Presentation changed locally. Save view to persist it." ); }};
  }
  window.NativeGraphSavedViews = {mount};
})();
