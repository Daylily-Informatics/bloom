/* An eligibility decision belongs to one complete proposed physical pool membership. */
(() => {
  "use strict";
  const {config, request, text, objectLink, actionLink, showError} = window.BloomAPI;
  const {read, write, byId, post, guard, command, receipt, table, indexLabel, physicalWells, canonicalWell,
    storagePrefix, button, poolScope, poolActionScope} = window.BloomLibraryBench;
  const panel = byId("pool-tools"), form = byId("pool-form"), e = form.elements;
  const target = byId("pool-result"), status = byId("pool-status"), tubeOutput = byId("pool-tube");
  const refreshButton = byId("pool-refresh"), evaluateButton = byId("pool-retry-eval"), commitButton = byId("pool-commit");
  const plan = window.BloomBenchPlan;
  const page = new URLSearchParams(location.search);
  const picks = new Map(), storage = storagePrefix + "pool-proposal:" + (plan.id || "standalone") +
    (page.has("pilot_workset_euid") ? ":" + page.get("pilot_workset_euid") : "");
  let tube = null, active = null, policyRequested = false, waitingOnPlan = false;
  function controls(state) {
    if (!refreshButton) return;
    refreshButton.hidden = !(active || waitingOnPlan);
    evaluateButton.hidden = Boolean(plan.id) || !active || Boolean(state?.decision_receipt_euid);
    commitButton.hidden = !(active && state?.outcome === "PASS" && state.decision_receipt_euid && state.ready !== false);
  }
  function invalidate() {
    active = null;
    waitingOnPlan = false;
    byId("pool-observations").replaceChildren();
    sessionStorage.removeItem(storage);
    controls(null); status.replaceChildren(); target.replaceChildren();
  }
  function membersTable(members) {
    return table(["Library content", "Library plate / well", "Stock plate / well", "Assigned index"],
      members.map(member => {
        const source = text("span", ""), stock = text("span", "");
        if (member.library_plate_euid) source.append(objectLink(member.library_plate_euid), document.createTextNode(" / "));
        if (member.library_well_euid) source.append(objectLink(member.library_well_euid, member.library_well || member.library_well_euid));
        if (member.stock_plate_euid) stock.append(objectLink(member.stock_plate_euid), document.createTextNode(" / "));
        if (member.stock_well_euid) stock.append(objectLink(member.stock_well_euid, member.stock_well || member.stock_well_euid));
        return [objectLink(member.library_euid), source, stock, indexLabel(member.sequencing_index)];
      }));
  }
  function findings(parent, entries) {
    if (!entries?.length) return;
    const list = document.createElement("ul");
    for (const entry of entries) {
      const li = text("li", entry.message || entry.reason || entry.code || "Decision finding");
      const refs = new Set([...(entry.library_euids || []), ...(entry.library_well_euids || []),
        entry.library_euid, entry.library_well_euid].filter(Boolean));
      for (const euid of refs) li.append(document.createTextNode(" · "), objectLink(euid));
      list.append(li);
    }
    parent.append(list);
  }
  function amountFields(title, values, onChange) {
    const panel = text("details", ""), fields = text("div", "", "library-fields");
    panel.append(text("summary", title), fields);
    for (const [key, caption] of [["value", "Amount"], ["unit", "Unit"], ["method", "Method"], ["method_revision", "Method revision"]]) {
      const label = text("label", caption);
      const field = document.createElement(key === "unit" ? "select" : "input");
      if (key === "value") { field.type = "number"; field.step = "any"; field.min = "0"; }
      if (key === "unit") field.append(new Option("Choose…", ""), new Option("µL", "uL"), new Option("ng", "ng"));
      field.value = values[key] ?? "";
      field.addEventListener("input", () => {
        if (field.value.trim()) values[key] = key === "value" ? field.valueAsNumber : field.value.trim();
        else delete values[key];
        onChange();
      });
      label.append(field);
      fields.append(label);
    }
    return panel;
  }
  function renderPicks() {
    byId("pool-picks").replaceChildren(...[...picks].map(([id, well]) => {
      const li = text("li", "");
      if (well.plate) li.append(objectLink(well.plate), document.createTextNode(" / "));
      li.append(objectLink(id, well.address || id), document.createTextNode(well.demands?.length ? " · " + well.demands.length + " pooling request(s)" : ""),
        button("Remove", () => { picks.delete(id); invalidate(); renderPicks(); }),
        amountFields("Proposed amount (optional)", well.proposed ??= {}, invalidate));
      return li;
    }));
  }
  function showTube() {
    tubeOutput.replaceChildren();
    if (!tube) return;
    tubeOutput.append(objectLink(tube.destination_tube_euid, "Physical tube " + tube.destination_tube_euid));
    if (tube.pool_euid) {
      tubeOutput.append(text("p", "Additions keep the existing pool content and append dated contributions."),
        objectLink(tube.pool_euid, "Existing pool " + tube.pool_euid),
        document.createTextNode(" · membership revision " + tube.pool_revision));
      if (tube.members?.length) {
        const detail = document.createElement("details");
        detail.append(text("summary", tube.members.length + " existing libraries"), membersTable(tube.members)); tubeOutput.append(detail);
      }
      findings(tubeOutput, tube.issues);
    } else {
      tubeOutput.append(text("p", "This tube is empty. Recording the first pool creates its content EUID."));
    }
  }
  function requireSelection() {
    if (!tube || tube.destination_tube_euid !== e.tube.value.trim()) throw new Error("Load the destination pool tube first.");
    if (!picks.size) throw new Error("Select the library wells to add.");
    if (tube.platform && tube.platform !== e.platform.value) throw new Error("The selected platform differs from the pool in this tube.");
    const name = tube.pool_euid || e.poolname.value.trim();
    if (!name) throw new Error("Give the new pool a name.");
    const amounts = Object.fromEntries([...picks].filter(([, well]) => Object.keys(well.proposed).length)
      .map(([id, well]) => [id, well.proposed]));
    const claims = Object.assign({}, ...[...picks.values()].map(well => well.claims));
    return {...poolScope(), platform: e.platform.value, name, purpose: e.purpose.value, destination_tube_euid: tube.destination_tube_euid,
      ...(Object.keys(amounts).length ? {proposed_amounts: amounts} : {}),
      ...(Object.keys(claims).length ? {pooling_claim_euids: claims} : {}),
      ...(tube.pool_euid ? {prior_pool_euid: tube.pool_euid, expected_pool_revision: tube.pool_revision} : {}),
      pooling_demand_euids: [...new Set([...picks.values()].flatMap(well => well.demands || []))], source_well_euids: [...picks.keys()]};
  }
  function statusOf(data) {
    const decision = data.decision || data;
    return {status: data.status, ready: data.ready, outcome: decision.outcome, decision_receipt_euid: decision.decision_receipt_euid,
      findings: decision.findings || [], rule_pin: data.rule_pin || decision.rule_pin};
  }
  function showDecision(data) {
    const verdict = statusOf(data);
    active.receipt = verdict.decision_receipt_euid || null;
    active.outcome = verdict.outcome || null;
    sessionStorage.setItem(storage, JSON.stringify(active));
    status.replaceChildren(objectLink(active.euid, "Pool proposal " + active.euid));
    const descriptions = {PASS: "PASS — this exact membership may be recorded.", FAIL: "FAIL — revise the selected libraries.",
      PENDING: "PENDING — resolve the missing index or source evidence."};
    status.append(text("p", descriptions[verdict.outcome] || String(verdict.status || "Awaiting decision").replaceAll("_", " ")));
    if (verdict.rule_pin) status.append(text("small", verdict.rule_pin.rule_key + " " + verdict.rule_pin.release +
      " · decoding profile " + verdict.rule_pin.profile_revision));
    findings(status, verdict.findings);
    if (verdict.decision_receipt_euid) status.append(document.createElement("br"),
      objectLink(verdict.decision_receipt_euid, "Decision receipt"));
    controls(verdict);
    const observations = byId("pool-observations");
    observations.replaceChildren();
    if (commitButton && !commitButton.hidden) {
      observations.append(text("p", "Record observed amounts only when known. Blank entries remain unknown."));
      active.actual ??= {};
      for (const id of active.selection.source_well_euids) {
        const proposed = active.selection.proposed_amounts?.[id];
        const caption = proposed ? " · proposed " + proposed.value + " " + proposed.unit : "";
        observations.append(amountFields("Observed amount for " + id + caption, active.actual[id] ??= {},
          () => sessionStorage.setItem(storage, JSON.stringify(active))));
      }
    }
  }
  function showProposal(data) {
    const input = data.decision_input;
    if (!input) return;
    target.replaceChildren(text("p", "Complete proposed membership · " + input.platform));
    if (input.members?.length) target.append(membersTable(input.members));
    findings(target, input.structural_issues);
  }
  function activeUrl() { return "/pools/proposals/" + encodeURIComponent(active.euid); }
  function loadDecision() {
    if (!active) throw new Error("Select a pool proposal.");
    return request(read + activeUrl()).then(data => { showProposal(data); showDecision(data); });
  }
  async function evaluate() {
    if (!active) throw new Error("Prepare a pool proposal first.");
    const data = await post(write + activeUrl() + "/evaluate", {});
    showProposal(data); showDecision(data);
  }
  function bind(node, type, handler) {
    if (node) node.addEventListener(type, guard(panel, status, handler));
  }
  for (const field of [e.platform, e.purpose, e.poolname, e.source_plate, e.wells]) field.addEventListener("input", invalidate);
  e.tube.addEventListener("input", () => {
    tube = null; tubeOutput.replaceChildren(); e.poolname.readOnly = false; e.poolname.required = true; invalidate();
  });
  bind(byId("pool-load"), "click", async () => {
    invalidate(); tube = null; tubeOutput.replaceChildren();
    if (!e.tube.value.trim()) throw new Error("Scan the pool tube.");
    tube = await request(read + "/pools/tubes/" + encodeURIComponent(e.tube.value.trim()));
    if (tube.pool_euid) {
      e.platform.value = tube.platform; e.poolname.value = tube.pool_euid;
    }
    e.poolname.required = !tube.pool_euid;
    e.poolname.readOnly = Boolean(tube.pool_euid);
    showTube();
  });
  bind(byId("pool-add"), "click", async () => {
    const plate = e.source_plate.value.trim();
    const addresses = e.wells.value.trim().split(/[\s,;]+/).map(canonicalWell);
    if (new Set(addresses).size !== addresses.length) throw new Error("The selection repeats a library well.");
    const resolved = await physicalWells(plate, addresses);
    for (const id of resolved.values()) if (picks.has(id)) throw new Error("This selection repeats a previously selected library well.");
    invalidate(); for (const address of addresses) picks.set(resolved.get(address), {plate, address});
    e.wells.value = ""; e.source_plate.value = ""; renderPicks();
  });
  bind(form, "submit", async event => {
    const selection = requireSelection();
    invalidate();
    if (event.submitter?.value !== "evaluate") {
      const full = await post(read + "/pools/preview", selection);
      target.append(text("p", "Preview of the existing and proposed members"));
      if (full.members?.length) target.append(membersTable(full.members));
      findings(target, full.structural_issues || full.issues);
      return;
    }
    if (plan.id) {
      await plan.assertStage("pool");
      await plan.attach("pool", {pool: selection});
      waitingOnPlan = true; controls(null);
      status.textContent = "Picks saved. Ekman can now prepare and evaluate this pool.";
      return;
    }
    const proposal = await command("/pools/proposals", "Prepare complete sequencing pool membership", {...selection, ...poolActionScope(), origin: "standalone"});
    active = {euid: proposal.proposal_euid, selection, picks: [...picks]};
    sessionStorage.setItem(storage, JSON.stringify(active));
    showProposal(proposal); showDecision(proposal);
    await evaluate();
  });
  async function refreshPlan() {
    const ctx = await plan.refresh(), selected = ctx.selection || {};
    if (selected.pool_commit_operation_key) {
      invalidate(); status.textContent = "Physical pooling is recorded for this Plan activity.";
      return;
    }
    if (!selected.pool) return;
    waitingOnPlan = true; controls(null);
    if (!selected.proposal_euid) { status.textContent = "Picks recorded. Waiting for Ekman to evaluate the proposed membership."; return; }
    active = {euid: selected.proposal_euid, selection: selected.pool, picks: [...picks]};
    await loadDecision();
  }
  bind(refreshButton, "click", () => plan.id ? refreshPlan() : loadDecision());
  bind(evaluateButton, "click", evaluate);
  bind(commitButton, "click", async () => {
    if (!active || active.outcome !== "PASS" || !active.receipt) throw new Error("An eligible decision for the exact proposal is required.");
    const amounts = Object.fromEntries(Object.entries(active.actual).filter(([, amount]) => Object.keys(amount).length));
    const data = await command("/pools/compose", "Record approved physical library pool membership",
      {...active.selection, ...poolActionScope(), proposal_euid: active.euid, decision_receipt_euid: active.receipt,
        ...(Object.keys(amounts).length ? {actual_amounts: amounts} : {})});
    // Keep the winning native result visible; a subsequent addition starts with a fresh tube read.
    invalidate(); picks.clear(); renderPicks(); tube = null; tubeOutput.replaceChildren();
    e.poolname.readOnly = false; e.poolname.required = true;
    target.append(text("p", "Pooling recorded · membership revision " + data.pool_revision), objectLink(data.pool_euid, "Pool content " + data.pool_euid),
      document.createTextNode(" · "), objectLink(data.destination_tube_euid, "Physical tube " + data.destination_tube_euid));
    if (data.contributions.length) {
      const amount = value => value ? value.value + " " + value.unit + " · " + value.method + " " + value.method_revision : "Unknown";
      target.append(table(["Library", "Source well", "Proposed amount", "Observed amount"],
        data.contributions.map(row => [objectLink(row.library_euid), objectLink(row.source_well_euid),
          amount(row.proposed_amount), amount(row.actual_amount)])));
    }
    receipt(target, data);
    target.append(document.createTextNode(" · "), actionLink("runs", data.pool_euid, "Set up a sequencing run",
      {platform: e.platform.value, source_tube: data.destination_tube_euid, ...poolScope()}));
    if (plan.id) await plan.attachReceipt("pool", {pool_commit_operation_key: data.operation_id}, target);
    document.dispatchEvent(new Event("bloom-pooling-recorded"));
  });
  function pickDemand(row) {
    const scope = poolScope();
    if ((row.pilot_workset_euid || null) !== (scope.pilot_workset_euid || null))
      throw new Error("Open this request's pooling queue before selecting its library.");
    if (!row.library_well_euid || !row.library_plate_euid) throw new Error("This request needs a resolved source plate and well.");
    if ((picks.size || tube?.platform) && e.platform.value !== row.platform) throw new Error("The pool already has a different platform.");
    if (picks.size && e.purpose.value !== row.purpose) throw new Error("These requests have different pooling purposes.");
    if (row.target_pool_euid && tube?.pool_euid !== row.target_pool_euid) throw new Error("Load the target pool tube for this addition first.");
    const existing = picks.get(row.library_well_euid);
    if (existing?.demands?.includes(row.demand_euid)) throw new Error("This pooling request is already selected.");
    invalidate(); e.platform.value = row.platform; e.purpose.value = row.purpose;
    const position = row.position;
    const address = typeof position === "string" ? position : position ? position.row + String(position.column) : row.library_well_euid;
    const claims = {...existing?.claims};
    if (row.claim) claims[row.demand_euid] = row.claim.operation_receipt_euid;
    picks.set(row.library_well_euid, {...existing, plate: row.library_plate_euid, address, claims,
      demands: [...(existing?.demands || []), row.demand_euid]});
    renderPicks();
  }
  window.BloomPoolPicker = {pickDemand};
  function showExistingContributions(ctx) {
    const area = byId("pool-plan-candidates");
    area.replaceChildren();
    if (ctx.context_kind !== "test") return;
    for (const pool of ctx.candidates?.pools || []) for (const rec of pool.contribution_receipts || []) {
      if (!rec.operation_receipt_euid || !rec.operation_id || !rec.proposal_euid || !rec.decision_receipt_euid) continue;
      if (!area.childElementCount) area.append(text("h3", "Recorded contributions from this Test's library"));
      const item = text("p", "");
      item.append(objectLink(pool.pool_euid, "Pool " + pool.pool_euid), document.createTextNode(" · revision " + rec.pool_revision + " · "),
        objectLink(rec.operation_receipt_euid, "Contribution receipt"));
      if (config.can_write && !ctx.selection?.pool_commit_operation_key)
        item.append(button("Use this contribution for this Test", guard(area, status, async () => {
          const proposal = await request(read + "/pools/proposals/" + encodeURIComponent(rec.proposal_euid));
          await plan.attach("pool", {pool: {...proposal.selection, ...poolScope()}, proposal_euid: rec.proposal_euid, pool_commit_operation_key: rec.operation_id});
          await refreshPlan();
        })));
      area.append(item);
    }
  }
  document.addEventListener("bloom-plan-work-ready", event => {
    const ctx = event.detail;
    if (ctx.stage !== "pool") return;
    e.platform.value = ctx.platform;
    showExistingContributions(ctx);
    if (config.can_write) form.querySelector("button[value=evaluate]").textContent = "Send selected wells to Ekman";
    if (refreshButton) refreshButton.textContent = "Refresh Plan decision";
    refreshPlan().catch(error => showError(status, error));
  });
  panel.addEventListener("toggle", async () => {
    if (!panel.open || policyRequested) return;
    policyRequested = true;
    const policy = byId("pool-policy");
    try {
      const configured = await request(read + "/pools/policy");
      const policyData = configured.policies?.[configured.default_scope];
      const pin = policyData?.rule_pin;
      policy.textContent = pin ? "Pool policy · " + configured.default_scope + " · " + pin.rule_key + " " + pin.release +
        (policyData.approval_evidence ? "" : " · awaiting approval") : "An approved pool policy has not been configured.";
    } catch (error) { policyRequested = false; showError(policy, error); }
    const stored = sessionStorage.getItem(storage);
    if (plan.id || active || !stored || !config.can_write) return;
    try {
      active = JSON.parse(stored);
      e.tube.value = active.selection.destination_tube_euid;
      e.platform.value = active.selection.platform; e.poolname.value = active.selection.name;
      for (const [id, well] of active.picks) picks.set(id, well);
      renderPicks(); controls(null);
      await loadDecision();
    } catch (error) { showError(status, error); }
  });
})();
