/* The queue lists explicit demands. The editor can also select an arbitrary library by plate and well. */
(() => {
  "use strict";
  const {config, text, request, objectLink, showError} = window.BloomAPI;
  const {read, byId, table, guard, command, button, receipt, storagePrefix, poolScope, poolActionScope} = window.BloomLibraryBench;
  const plan = window.BloomBenchPlan, panel = byId("pool-tools"), filters = byId("pool-queue-filters");
  const list = byId("pool-queue-items"), manual = byId("pool-demand-form");
  const more = byId("pool-queue-more");
  let nextCursor = null;
  const visible = new Map();
  let generation = 0, opened = false;
  let scopeLinks;
  const choices = byId("pool-queue-scopes");
  const pageQuery = new URLSearchParams(location.search);
  for (const key of ["platform", "request_kind", "state"]) {
    const value = pageQuery.get(key);
    if (value && [...filters.elements[key].options].some(option => option.value === value)) filters.elements[key].value = value;
  }
  function queueLink(scope) {
    const linkQuery = new URLSearchParams(scope);
    for (const key of ["platform", "request_kind", "state"]) {
      if (filters.elements[key].value) linkQuery.set(key, filters.elements[key].value);
    }
    return "/bench?" + linkQuery + "#pool-tools";
  }
  function showScopes(available, scope) {
    choices.replaceChildren();
    const active = available.find(item => item.pilot_workset_euid === scope.pilot_workset_euid);
    byId("pool-queue-title").textContent = scope.pilot_workset_euid ? "TESTING pooling queue · " + (active?.name || scope.pilot_workset_euid) : "Pooling queue";
    if (manual) manual.closest("details").hidden = Boolean(scope.pilot_workset_euid || plan.id);
    if (scope.pilot_workset_euid) {
      choices.append(objectLink(scope.pilot_workset_euid, "Workset " + scope.pilot_workset_euid));
      const ordinary = text("a", "Open ordinary pooling queue", "btn btn-outline");
      ordinary.href = queueLink({}); choices.append(ordinary);
    }
    for (const item of available) {
      if (item.work_scope !== "pilot-exercise" || item === active) continue;
      const a = text("a", "Open TESTING queue · " + item.name, "btn btn-outline");
      a.href = queueLink({work_scope:item.work_scope, pilot_workset_euid:item.pilot_workset_euid});
      choices.append(a);
    }
  }
  const words = str => String(str || "").replaceAll("_", " ");
  function anchor(euid) { return euid ? objectLink(euid) : document.createTextNode("Unresolved"); }
  function locationOf(row) {
    const cell = document.createElement("span");
    cell.append(anchor(row.library_plate_euid), document.createTextNode(" / "));
    const pos = row.position;
    const name = typeof pos === "string" ? pos : pos ? pos.row + String(pos.column) : "";
    if (row.library_well_euid) cell.append(objectLink(row.library_well_euid, name || row.library_well_euid));
    return cell;
  }
  async function act(row, action, target, kind) {
    try {
      if (action === "pick") {
        window.BloomPoolPicker.pickDemand(row);
        target.textContent = "Added to selection."; return;
      }
      if (action === "draw") {
        window.BloomBenchPlan.selectResequencingDraw(row);
        target.textContent = "Selected for a new carrier load."; return;
      }
      const details = action === "claims" ? {claim_kind: kind} : {claim_euid: row.claim.operation_receipt_euid};
      await command("/bench/pooling-demands/" + encodeURIComponent(row.demand_euid) + "/" + action,
        action === "claims" ? "Claim pooling work" : "Release pooling claim", {...poolActionScope(), ...details});
      await load();
    } catch (error) { showError(target, error); }
  }
  function actions(row) {
    const div = document.createElement("div"), note = text("small", "");
    const claim = row.claim, owned = row.claim_owned_by_me;
    if (config.can_write && row.state !== "fulfilled") {
      const available = row.reservation_status === "unreserved";
      const canPick = (available || (owned && row.reservation_status === "reserved")) &&
        !["awaiting_index", "awaiting_location"].includes(row.readiness);
      if (canPick) div.append(button("Select well", () => act(row, "pick", note)));
      if (!claim && available) div.append(button("Claim library", () => act(row, "claims", note, "library")));
      if ((!claim || (owned && row.reservation_status === "existing_pool")) && row.request_kind === "resequencing") {
        if (!claim) div.append(button("Claim draw", () => act(row, "claims", note, "existing_pool")));
        if (plan.id) {
          const open = text("a", "Load an existing pool", "btn btn-outline btn-sm");
          open.href = "/bench?" + new URLSearchParams({...poolScope(), draw_demand:row.demand_euid, return_plan_work:plan.id}) + "#pool-draw-tools";
          div.append(open);
        } else div.append(button("Load an existing pool", () => act(row, "draw", note)));
      }
      if (owned) div.append(button("Release claim", () => act(row, "releases", note)));
    }
    div.append(note); return div;
  }
  async function load(extend = false) {
    opened = true;
    const current = ++generation;
    const params = new URLSearchParams({state: filters.elements.state.value});
    for (const key of ["platform", "request_kind"])
      if (filters.elements[key].value) params.set(key, filters.elements[key].value);
    if (extend && nextCursor !== null) params.set("cursor", nextCursor);
    if (!extend) { visible.clear(); nextCursor = null; more.hidden = true; }
    more.disabled = true;
    try {
      const scope = poolScope();
      Object.entries(scope).forEach(([key, value]) => params.set(key, value));
      if (scope.pilot_workset_euid) byId("pool-queue-title").textContent = "TESTING pooling queue · " + scope.pilot_workset_euid;
      if (manual) manual.closest("details").hidden = Boolean(scope.pilot_workset_euid || plan.id);
      if (!extend) list.textContent = "Loading pooling work…";
      if (!scopeLinks) scopeLinks = request(read + "/bench/pooling-scopes").catch(error => { scopeLinks = null; throw error; });
      scopeLinks.then(scopes => { if (generation === current) showScopes(scopes.items, scope); })
        .catch(error => { if (generation === current) showError(choices, error); });
      const result = await request(read + "/bench/pooling-queue?" + params);
      if (generation !== current) return;
      for (const row of result.items) visible.set(row.demand_euid, row);
      nextCursor = result.next_cursor; more.hidden = nextCursor === null;
      const items = [...visible.values()];
      if (!items.length) { list.textContent = "No pooling requests match this selection."; return; }
      list.replaceChildren(table(["Pooling request", "Pick from", "Purpose", "State", "Actions"], items.map(row => {
        const job = document.createElement("span");
        job.append(objectLink(row.demand_euid, row.atlas_test_euid ? "Test " + row.atlas_test_euid : "Manual request"),
          text("small", words(row.request_kind) + (row.reason ? " · " + row.reason : "")));
        if (row.library_euid) job.append(objectLink(row.library_euid, "Library " + row.library_euid));
        if (row.prior_run_euid) job.append(objectLink(row.prior_run_euid, "Previous run " + row.prior_run_euid));
        if (row.decision_evidence?.target_euid) job.append(text("small", "Dewey forecast decision " +
          row.decision_evidence.target_euid + " · revision " + row.decision_evidence.revision));
        const state = text("span", [words(row.state), words(row.readiness)].filter(Boolean).join(" · "));
        for (const reason of (row.reasons || [])) state.append(text("small", typeof reason === "string" ? words(reason) : reason.message || words(reason.code)));
        if (row.claim?.operator) state.append(text("small", "Claimed by " + row.claim.operator));
        const message = {
          reserved: "Library reserved for this request",
          reserved_for_bench: "Library reserved for bench work",
          reserved_for_pooling: "Library reserved for a different pooling request",
          existing_pool: "Existing pool draw only",
          needs_reconciliation: "Review this claim before use. Release and reclaim historical requests."
        }[row.reservation_status];
        if (message) state.append(text("small", message));
        if (row.claim?.operation_receipt_euid) state.append(objectLink(row.claim.operation_receipt_euid, "Claim receipt"));
        if (row.fulfillment?.operation_receipt_euid) state.append(objectLink(row.fulfillment.operation_receipt_euid,
          row.fulfillment.kind === "new_draw" ? "Carrier loading receipt" : "Pooling receipt"));
        return [job, locationOf(row), words(row.purpose), state, actions(row)];
      })));
    } catch (error) {
      if (generation === current) {
        if (extend) list.append(text("p", error.message, "labware-error")); else showError(list, error);
      }
    } finally { if (generation === current) more.disabled = false; }
  }
  filters.addEventListener("submit", event => { event.preventDefault(); load(); });
  filters.addEventListener("change", () => load());
  more.addEventListener("click", () => load(true));
  panel.addEventListener("toggle", () => { if (panel.open && !opened) load(); });
  if (location.hash === "#pool-tools" && !plan.id) panel.open = true;
  document.addEventListener("bloom-pooling-recorded", () => load());
  document.addEventListener("bloom-plan-work-ready", event => {
    if (event.detail.stage !== "pool") return;
    filters.elements.platform.value = event.detail.platform;
    if (manual) manual.closest("details").hidden = true;
    load();
  });
  if (!manual) return;
  const out = byId("pool-demand-result"), e = manual.elements;
  e.kind.addEventListener("change", () => {
    const grouping = byId("demand-related-pool");
    grouping.hidden = e.kind.value === "initial"; e.related_pool.required = !grouping.hidden;
    grouping.querySelector("span").textContent = e.kind.value === "repool" ? "Preceding pool content EUID" : "Existing target pool content EUID";
  });
  manual.addEventListener("submit", guard(manual, out, async () => {
    if (plan.id || poolScope().work_scope) throw new Error("Open the ordinary standalone bench for a separate manual request.");
    const values = {origin: "manual", platform: e.platform.value, purpose:e.purpose.value, library_euid: e.library.value.trim(),
      request_kind:e.kind.value, reason:e.reason.value.trim()};
    if (values.request_kind === "top_off") values.target_pool_euid = e.related_pool.value.trim();
    if (values.request_kind === "repool") values.prior_pool_euid = e.related_pool.value.trim();
    const slot = storagePrefix + "manual-demand";
    const pending = JSON.parse(sessionStorage.getItem(slot) || "null");
    const body = JSON.stringify(values);
    const key = pending?.body === body ? pending.key : "bench-pooling-demand:" + crypto.randomUUID();
    sessionStorage.setItem(slot, JSON.stringify({body, key}));
    const data = await command("/bench/pooling-demands", "Request manual pooling work", {...values, work_key:key});
    sessionStorage.removeItem(slot);
    filters.elements.platform.value = e.platform.value;
    filters.elements.state.value = "open";
    out.replaceChildren(text("p", "Pooling work requested.")); receipt(out, data);
    e.library.value = ""; e.reason.value = ""; e.related_pool.value = "";
    await load();
  }));
})();
