/* An Ekman work link carries only a native Bloom context. The server owns its tenant and purpose. */
(() => {
  "use strict";
  const {config, request, text, objectLink, showError} = window.BloomAPI;
  const {byId, read, command, guard, receipt, storagePrefix, button, poolScope, poolActionScope} = window.BloomLibraryBench;
  const id = new URLSearchParams(location.search).get("plan_work");
  const path = "/bench/plan-contexts/" + encodeURIComponent(id || "");
  const notice = byId("library-plan-context");
  const storage = storagePrefix + "plan-link:" + id;
  const titles = {stock: "Prepare stock plates", index: "Apply stock indexes", pool: "Select and pool libraries", draw: "Load a sequencing carrier"};
  const panels = {stock: "stock-map-tools", index: "index-assignment-tools", pool: "pool-tools", draw: "pool-draw-tools"};
  let context = null;
  async function readContext() {
    const value = await request(read + path);
    if (value.context_euid !== id || !titles[value.stage]) throw new Error("Bloom did not return the requested Plan work context.");
    context = value;
    return context;
  }
  function link(label, href) { const a = text("a", label); a.href = href; return a; }
  function identify() {
    const testQueue = context.work_scope === "pilot-exercise" ? "?" + new URLSearchParams(poolScope()) + "#pool-tools" : "";
    const title = context.activity_key === "ontReferenceScreen" ? "Select the sealed ONT screening sheet" : titles[context.stage];
    notice.replaceChildren(text("strong", title + " · " + context.platform),
      document.createTextNode(" · "), objectLink(id, "Bloom work context"),
      document.createTextNode(" · "), link(testQueue ? "Open TESTING pooling queue" : "Open standalone bench", "/bench" + testQueue));
    if (context.atlas_test_euid) notice.append(text("small", " Test " + context.atlas_test_euid));
    if (context.work_scope === "pilot-exercise") notice.append(text("strong", " · TESTING workset " + context.pilot_workset_euid));
  }
  async function savePatch(patch) {
    const body = {expected_selection_euid: patch.expected, selection: patch.selection};
    const result = await command(path + "/selections", "Record selections for the assigned Plan activity", body);
    context.selection_euid = result.selection_euid;
    context.selection = {...(context.selection || {}), ...patch.selection};
    return result;
  }
  function surfacePending(error) {
    identify();
    notice.append(text("p", "The Plan handoff is unfinished. " + error.message, "labware-error"),
      button("Resume handoff", () => recover().catch(surfacePending)));
  }
  async function recover() {
    const saved = sessionStorage.getItem(storage);
    if (!saved) return;
    const pending = JSON.parse(saved);
    await readContext();
    if (context.selection_euid !== pending.expected) {
      const selected = context.selection || {};
      const applied = Object.entries(pending.selection).every(([key, value]) => JSON.stringify(selected[key]) === JSON.stringify(value));
      if (!applied) throw new Error("Another operator updated this Plan activity. Review its current selection before changing it.");
    } else {
      await savePatch(pending);
    }
    sessionStorage.removeItem(storage); identify();
  }
  async function assertStage(stage) {
    if (!id) return null;
    if (!context) await readContext();
    if (context.stage !== stage) throw new Error("Open the " + titles[stage] + " activity for this operation.");
    if (sessionStorage.getItem(storage)) throw new Error("Resume the unfinished Plan handoff first.");
    return context;
  }
  async function attach(stage, selection) {
    if (!id) return;
    const current = await assertStage(stage);
    const pending = {expected: current.selection_euid || null, selection};
    sessionStorage.setItem(storage, JSON.stringify(pending));
    try {
      await savePatch(pending);
      sessionStorage.removeItem(storage); identify();
      notice.append(text("p", "Selection recorded for this Plan activity."));
    } catch (error) {
      surfacePending(error);
      throw new Error("The physical work and Plan handoff have separate receipts. Use Resume handoff above.");
    }
  }
  async function attachReceipt(stage, selection, output) {
    try { await attach(stage, selection); }
    catch (error) { output.append(text("p", error.message, "labware-error")); }
  }
  async function attachDraws(newKeys, output) {
    const ctx = await assertStage("draw");
    const known = ctx.selection || {};
    const keys = [...new Set([...(known.draw_operation_keys || []), known.draw_operation_key, ...newKeys].filter(Boolean))];
    await attachReceipt("draw", {draw_operation_keys: keys}, output);
  }
  function recordedDraws(ctx) {
    const target = byId("plan-draw-candidates");
    target.replaceChildren();
    const pools = ctx.candidates?.pools || [];
    const rows = pools.flatMap(pool => pool.draws || []);
    if (!rows.length) return;
    target.append(text("h3", "Existing loads that included this library"));
    for (const draw of rows) {
      const line = text("p", "");
      line.append(objectLink(draw.run_euid, "Run " + draw.run_euid), document.createTextNode(" · "),
        objectLink(draw.carrier_euid, "Carrier " + draw.carrier_euid), document.createTextNode(" · " + draw.drawn_at + " "),
        objectLink(draw.operation_receipt_euid, "Loading receipt"));
      if (config.can_write) line.append(button("Use this recorded load", guard(target, byId("draw-result"), async () => {
        await attachDraws([draw.operation_id], byId("draw-result"));
      })));
      target.append(line);
    }
  }
  function screeningScopes(ctx) {
    const target = byId("plan-draw-candidates"), status = byId("draw-result");
    byId("pool-draw-form").hidden = true;
    byId("pool-draw-tools").querySelector("summary").textContent = "Match an independent ONT reference screen";
    const scopes = ctx.candidates.screening_scopes;
    target.replaceChildren(text("p", "Choose the sealed sheet for this Test’s library, positive control and no-template control. The engineering Plan maps each library to its historical screening evidence."));
    if (!scopes.length) target.append(text("p", "Waiting for the qualified screening pool and its approved member sheet."));
    for (const row of scopes) {
      const item = text("p", "");
      item.append(objectLink(row.pool_euid, "Pool " + row.pool_euid), document.createTextNode(" · revision " + row.pool_revision + " · " + row.member_count + " libraries · "),
        objectLink(row.scope_receipt_euid, "Sheet " + row.scope_receipt_euid), document.createTextNode(" · "), objectLink(row.decision_receipt_euid, "Index decision"));
      if (ctx.selection.ont_qc_scope_operation_key === row.operation_key) item.append(text("strong", " · Selected"));
      else if (config.can_write) item.append(button("Use this sheet", guard(target, status, async () => {
        await attach("draw", {ont_qc_scope_operation_key: row.operation_key});
        screeningScopes(context);
      })));
      target.append(item);
    }
  }
  function expectedForm(ctx) {
    if (!config.can_write) return;
    byId("plan-acquisitions").hidden = false;
    const inputs = byId("expected-acquisitions"), closed = byId("acquisitions-complete");
    const current = ctx.selection || {};
    inputs.value = (current.expected_acquisitions || []).map(a => a.run_euid + " " + a.carrier_euid).join("\n");
    closed.checked = current.acquisition_set_closed === true;
    byId("acquisitions-save").addEventListener("click", guard(byId("plan-acquisitions"), byId("draw-result"), async () => {
      const acquisitions = inputs.value.trim().split(/\r?\n/).filter(Boolean).map(line => {
        const ids = line.trim().split(/[\s,;]+/);
        if (ids.length !== 2) throw new Error("Each line needs one run EUID and one carrier EUID.");
        return {run_euid: ids[0], carrier_euid: ids[1]};
      });
      if (closed.checked && !acquisitions.length) throw new Error("Select the expected acquisitions before marking the list complete.");
      await attach("draw", {expected_acquisitions: acquisitions, acquisition_set_closed: closed.checked});
    }));
    for (const pool of ctx.candidates?.pools || []) for (const d of pool.draws || []) {
      const pair = d.run_euid + " " + d.carrier_euid;
      byId("plan-acquisitions").append(button("Include " + d.run_euid + " / " + d.carrier_euid, () => {
        const lines = inputs.value.trim().split(/\r?\n/).filter(Boolean);
        if (!lines.includes(pair)) inputs.value = [...lines, pair].join("\n");
      }));
    }
  }
  const draw = byId("pool-draw-form"), result = byId("draw-result"), members = byId("draw-members");
  const drawDemands = new Map(), selectedDemands = byId("draw-resequencing-demands");
  const loadParams = new URLSearchParams(location.search);
  const plannedPool = loadParams.get("load_pool");
  if (!id && config.can_write && plannedPool && loadParams.get("load_run") && loadParams.get("load_carrier")) {
    byId("pool-draw-tools").open = true;
    draw.elements.run.value = loadParams.get("load_run");
    draw.elements.carrier.value = loadParams.get("load_carrier");
    if (loadParams.get("load_tube")) draw.elements.tube.value = loadParams.get("load_tube");
    result.append(text("p", "Confirm the physical source tube for the registered load."), objectLink(plannedPool, "Planned pool " + plannedPool));
  }
  function showDrawDemands() {
    selectedDemands.replaceChildren();
    selectedDemands.hidden = drawDemands.size === 0;
    if (!drawDemands.size) return;
    selectedDemands.append(text("h3", poolScope().pilot_workset_euid ? "TESTING resequencing requests for this load" : "Resequencing requests for this load"));
    for (const [key, demand] of drawDemands) {
      const item = text("p", "");
      item.append(objectLink(key), document.createTextNode(" · "), objectLink(demand.library_euid, "Library " + demand.library_euid),
        button("Remove", () => { drawDemands.delete(key); showDrawDemands(); }));
      selectedDemands.append(item);
    }
  }
  function selectResequencingDraw(row) {
    if (!config.can_write || id || row.request_kind !== "resequencing") throw new Error("Select an open resequencing request from the bench.");
    if (row.state === "fulfilled") throw new Error("This resequencing request is already fulfilled.");
    if (row.claim && (!row.claim_owned_by_me || row.reservation_status !== "existing_pool"))
      throw new Error("Select an unclaimed request or your own existing pool draw claim.");
    if ((row.pilot_workset_euid || null) !== (poolScope().pilot_workset_euid || null)) throw new Error("Open this request's pooling queue first.");
    if ([...drawDemands.values()].some(other => other.platform !== row.platform))
      throw new Error("Choose requests on the same sequencing platform for this carrier.");
    drawDemands.set(row.demand_euid, row); showDrawDemands();
    byId("pool-draw-tools").open = true; draw.elements.tube.focus();
  }
  window.BloomBenchPlan = {id, get: () => context, refresh: readContext, assertStage, attach, attachReceipt, selectResequencingDraw};
  if (!id && config.can_write && loadParams.get("draw_demand")) {
    const key = loadParams.get("draw_demand");
    byId("pool-draw-tools").open = true;
    Promise.resolve().then(() => request(read + "/bench/pooling-demands/" + encodeURIComponent(key) + "?" + new URLSearchParams(poolScope())))
      .then(selectResequencingDraw).catch(error => showError(result, error));
  }
  let source = null;
  draw.elements.tube.addEventListener("input", () => { source = null; members.replaceChildren(); });
  byId("draw-load").addEventListener("click", guard(draw, result, async () => {
    source = null; members.replaceChildren();
    const scanned = draw.elements.tube.value.trim();
    if (!scanned) throw new Error("Scan the tube used to load the instrument.");
    const value = await request(read + "/pools/tubes/" + encodeURIComponent(scanned));
    if (!value.pool_euid) throw new Error("This tube has no recorded sequencing pool.");
    if (plannedPool && value.pool_euid !== plannedPool) throw new Error("The scanned tube contains a different pool from this planned load. Open the new run setup for a different load.");
    source = value;
    members.append(objectLink(value.pool_euid, "Pool content " + value.pool_euid),
      document.createTextNode(" · revision " + value.pool_revision + " · " + value.members.length + " recorded libraries"));
  }));
  draw.addEventListener("submit", guard(draw, result, async () => {
    if (!config.can_write) return;
    const ctx = await assertStage("draw");
    if (!source || source.destination_tube_euid !== draw.elements.tube.value.trim())
      throw new Error("Look up the physical source tube first.");
    if (ctx && ctx.platform !== source.platform) throw new Error("The selected pool belongs to a different platform.");
    const data = await command("/pools/draws", "Record actual pool loading onto a sequencing carrier", {
      ...poolActionScope(), pool_euid: source.pool_euid, source_tube_euid: source.destination_tube_euid, expected_pool_revision: source.pool_revision,
      run_euid: draw.elements.run.value.trim(), carrier_euid: draw.elements.carrier.value.trim(), pooling_demand_euids: [...drawDemands.keys()],
      pooling_claim_euids: Object.fromEntries([...drawDemands].filter(([, row]) => row.claim)
        .map(([key, row]) => [key, row.claim.operation_receipt_euid]))});
    result.replaceChildren(text("p", "Loading recorded at " + data.drawn_at + "."), objectLink(data.pool_euid, "Pool content " + data.pool_euid),
      document.createTextNode(" · "), objectLink(data.carrier_euid, "Loaded carrier " + data.carrier_euid), document.createTextNode(" · "));
    receipt(result, data);
    source = null; members.replaceChildren(); draw.elements.carrier.value = "";
    if (drawDemands.size) {
      drawDemands.clear(); showDrawDemands(); document.dispatchEvent(new Event("bloom-pooling-recorded"));
    }
    if (loadParams.get("return_plan_work"))
      result.append(link("Return to Plan work", "/bench?" + new URLSearchParams({plan_work:loadParams.get("return_plan_work")})));
    if (ctx) await attachDraws([data.operation_id], result);
  }));
  if (id) {
    notice.hidden = false; notice.textContent = "Loading assigned Plan work…";
    readContext().then(async ctx => {
      identify();
      for (const [stage, panelId] of Object.entries(panels)) {
        const p = byId(panelId); p.hidden = stage !== ctx.stage;
        if (!p.hidden) p.open = true;
      }
      if (sessionStorage.getItem(storage)) {
        try { await recover(); } catch (error) { surfacePending(error); }
      }
      if (ctx.activity_key === "ontReferenceScreen") screeningScopes(context);
      else if (ctx.stage === "draw") { recordedDraws(context); expectedForm(context); }
      document.dispatchEvent(new CustomEvent("bloom-plan-work-ready", {detail: ctx}));
    }).catch(error => {
      for (const panelId of Object.values(panels)) byId(panelId).hidden = true;
      showError(notice, error);
      notice.append(link("Open standalone bench", "/bench"));
    });
  }
})();
