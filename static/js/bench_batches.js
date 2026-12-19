/* The roster is planned work. Only a linked physical receipt counts as processing. */
(() => {
  "use strict";
  const {request, text, objectLink, showError} = window.BloomAPI;
  const {read, byId, command, guard, table, button} = window.BloomLibraryBench;
  const base = read + "/bench", search = byId("batch-search"), roster = byId("batch-open");
  const matches = byId("batch-matches"), more = byId("batch-more"), status = byId("batch-status");
  const panel = byId("batch-detail"), form = byId("batch-event");
  const time = value => new Date(value).toLocaleString();
  const stages = {extraction: "Extraction", quant: "gDNA quant", library_prep: "Library preparation"};
  let query, selected, version = 0;

  function copyReceipt(euid) {
    const copy = button("Copy event EUID", async () => {
      try {
        await navigator.clipboard.writeText(euid);
        copy.textContent = "Copied";
      } catch {
        status.textContent = "Copy this event EUID manually · " + euid;
      }
    });
    return copy;
  }

  function history(member, batch) {
    const list = text("ol", "");
    for (const evt of member.history) {
      const row = text("li", "", evt.corrected_by ? "batch-corrected" : "");
      row.append(objectLink(evt.event_euid, evt.observation), " · " + time(evt.observed_at) +
        " · " + evt.operator, text("small", evt.observed_identifier + " — " + evt.reason));
      row.append(text("small", evt.event_euid), copyReceipt(evt.event_euid));
      if (evt.scan) row.append(objectLink(evt.scan.receipt_euid, "Scan · " + evt.scan.status));
      if (evt.workflow_plan) row.append(text("small", "Test " + evt.atlas_test_euid + " · Plan " + evt.workflow_plan.euid));
      if (evt.workflow_task_id) row.append(text("small", "Observed Ekman task · " + evt.workflow_task_id));
      if (evt.completion) {
        row.append(" ", objectLink(evt.completion_receipt_euid, "Physical receipt"),
          text("small", "Native operation recorded " + time(evt.completion.recorded_at)));
        if (evt.completion.assigned_to) row.append(text("small", "Claimed by " + evt.completion.assigned_to));
      }
      if (evt.corrected_by) row.append(" ", objectLink(evt.corrected_by, "Superseded by correction"));
      else if (form) row.append(button("Correct", () => observe(batch, member, evt.event_euid)));
      list.append(row);
    }
    return list;
  }

  function observe(batch, member, correction = null) {
    if (form.getAttribute("aria-busy") === "true") return;
    selected = {batch_euid: batch, item_euid: member.item_euid, supersedes_event_euid: correction};
    byId("member-title").textContent = (correction ? "Correct " + correction + " for " : "Record observation for ") + member.item_euid;
    form.reset();
    form.hidden = false;
    form.elements.observation.focus();
  }

  async function openBatch(euid) {
    const current = ++version;
    if (form) form.hidden = true;
    panel.replaceChildren();
    try {
      const data = await request(base + "/batches/" + encodeURIComponent(euid));
      if (version !== current) return;
      const heading = text("h3", data.station + " · " + stages[data.stage] + " · ");
      heading.append(objectLink(data.batch_euid));
      panel.append(heading, text("p", data.processed_count + " of " + data.roster_count +
        " members with physical completion evidence. Roster recorded by " + data.operator + " at " + time(data.recorded_at) + "."));
      panel.append(table(["Bench item / Test", "Source at selection", "Actual work", "History"], data.members.map(row => {
        const work = text("span", ""), link = text("a", row.item_euid);
        link.href = "/bench?" + new URLSearchParams({item: row.item_euid});
        work.append(link);
        if (row.queue_assignment) {
          const assignment = text("small", "At selection · ");
          assignment.append(objectLink(row.queue_assignment.receipt_euid, row.queue_assignment.name));
          work.append(assignment);
        }
        if (row.fulfillment) work.append(text("small", "Test " + row.fulfillment.atlas_test_euid));
        const material = text("span", "");
        material.append(objectLink(row.source_material_euid), document.createElement("br"), objectLink(row.source_location.holder_euid));
        if (row.scan) material.append(document.createElement("br"), objectLink(row.scan.receipt_euid, "Scan · " + row.scan.status));
        const outcome = text("div", "");
        outcome.append(text("strong", row.status), text("small", row.processed ? "Physical completion recorded" : "No physical completion recorded"));
        if (form) outcome.append(document.createElement("br"), button("Record observation", () => observe(euid, row)));
        return [work, material, outcome, history(row, euid)];
      })));
    } catch (error) {
      if (version === current) showError(panel, error);
    }
  }

  async function find(append) {
    if (!append) {
      const e = search.elements;
      query = new URLSearchParams();
      for (const name of ["stage", "station", "operator", "atlas_test_tenant_id", "atlas_test_euid"]) {
        if (e[name].value.trim()) query.set(name, e[name].value.trim());
      }
      for (const name of ["since", "until"]) {
        if (e[name].value) query.set(name, new Date(e[name].value).toISOString());
      }
      if (e.processed_only.checked) query.set("processed_only", "true");
      matches.replaceChildren();
      more.hidden = true;
    }
    const data = await request(base + "/batches?" + query);
    status.textContent = data.items.length ? "" : "No matching batches.";
    if (data.items.length) matches.append(table(["Batch", "Station", "Created", "Created by", "Roster"],
      data.items.map(row => [button(stages[row.stage] + " · " + row.batch_euid, () => openBatch(row.batch_euid)),
        row.station, time(row.recorded_at), row.operator, row.roster_count])));
    more.hidden = !data.next_cursor;
    if (data.next_cursor) query.set("cursor", data.next_cursor);
  }
  search.addEventListener("submit", guard(search, status, () => find(false)));
  more.addEventListener("click", guard(search, status, () => find(true)));
  const requested = new URLSearchParams(location.search).get("batch");
  if (requested) openBatch(requested);
  if (!roster) return;

  const picks = () => roster.elements.picks.value.trim().split(/\s+/).filter(Boolean);
  function count() { byId("batch-count").textContent = picks().length ? "(" + picks().length + ")" : ""; }
  const scanForm = byId("batch-scan"), scanOutput = byId("batch-scan-results");
  const sources = new Map();
  const assignments = new Map();
  let observedAt = null;
  roster.elements.picks.addEventListener("input", () => {
    const selected = new Set(picks());
    for (const id of sources.keys()) if (!selected.has(id)) sources.delete(id);
    for (const id of assignments.keys()) if (!selected.has(id)) assignments.delete(id);
    count();
  });
  function addScans(result, items) {
    if (roster.getAttribute("aria-busy") === "true") return;
    if (picks().length && roster.elements.stage.value !== result.stage) {
      status.textContent = "Finish the current roster before changing stage.";
      return;
    }
    roster.elements.stage.value = result.stage;
    const chosen = new Set(picks());
    for (const item of items) {
      chosen.add(item.item_euid);
      if (result.scan_receipt_euid) sources.set(item.item_euid, result.scan_receipt_euid);
    }
    roster.elements.picks.value = [...chosen].join("\n");
    count();
    status.textContent = chosen.size + " selected for the roster.";
  }
  function showScan(result) {
    const exact = [], rows = [];
    for (const row of result.rows) {
      const address = row.position ? row.position.row + row.position.column : "";
      const work = text("div", "");
      if (row.status === "matched") exact.push(...row.candidates);
      for (const item of row.candidates) {
        const candidate = text("div", [item.item_euid, item.atlas_test_euid, item.platform, item.state].filter(Boolean).join(" · "));
        candidate.append(button("Add this item", () => addScans(result, [item])));
        work.append(candidate);
      }
      rows.push([address, objectLink(row.holder_euid), row.status, work]);
    }
    scanOutput.replaceChildren(text("strong", result.status + " · " + exact.length + " unique matches"));
    if (result.scan_receipt_euid) {
      scanOutput.append(" · ", objectLink(result.scan_receipt_euid, "Scan receipt " + result.scan_receipt_euid));
    } else {
      scanOutput.append(text("p", "Preview only. Record the scan to retain a receipt for the roster."));
    }
    if (exact.length) scanOutput.append(button("Add unique matches", () => addScans(result, exact)));
    if (rows.length) scanOutput.append(table(["Position", "Holder", "Match", "Bench item / Test"], rows));
    else scanOutput.append(text("p", "No unique holder with available positions. Review the identifier and stage."));
  }
  scanForm.addEventListener("input", () => {
    const e = scanForm.elements;
    for (const field of [e.namespace, e.label_kind]) {
      field.required = e.kind.value === "printed";
      field.parentElement.hidden = !field.required;
    }
    observedAt = null;
    scanOutput.replaceChildren();
  });
  scanForm.addEventListener("submit", guard(scanForm, scanOutput, async event => {
    const e = scanForm.elements;
    const data = {stage: e.stage.value, platform: e.platform.value || null, state: e.state.value || null};
    if (e.kind.value === "printed") data.scanned_identifier = {
      namespace: e.namespace.value.trim(), kind: e.label_kind.value.trim(), value: e.value.value
    };
    else data.scanned_euid = e.value.value.trim();
    if (event.submitter?.value === "record") {
      observedAt ??= new Date().toISOString();
      const result = await command("/bench/batch-scans", "Record physical scan", {...data, observed_at: observedAt});
      observedAt = null;
      showScan(result);
    } else {
      showScan(await request(base + "/batch-scans/preview", {method: "POST", body: data}));
    }
  }));
  document.addEventListener("bloom:roster-pick", event => {
    if (roster.getAttribute("aria-busy") === "true") return;
    const item = event.detail, e = roster.elements;
    byId("batch-setup").open = true;
    if (picks().length && e.stage.value !== item.stage) {
      status.textContent = "Finish the current roster before changing stage.";
      return;
    }
    e.stage.value = item.stage;
    assignments.set(item.euid, item.queue_assignment?.receipt_euid ?? null);
    e.picks.value = [...new Set([...picks(), item.euid])].join("\n");
    count();
    status.textContent = picks().length + " selected for the roster.";
  });

  roster.addEventListener("submit", guard(roster, status, async () => {
    const data = await command("/bench/batches", "Record bench roster", {
      stage: roster.elements.stage.value, station: roster.elements.station.value.trim(), item_euids: picks(),
      ...(assignments.size ? {expected_assignments: Object.fromEntries(assignments)} : {}),
      ...(sources.size ? {scan_receipts: Object.fromEntries(sources)} : {})
    });
    roster.reset();
    sources.clear();
    assignments.clear();
    scanOutput.replaceChildren();
    count();
    byId("batch-setup").open = false;
    status.textContent = "Recorded roster " + data.batch_euid;
    await openBatch(data.batch_euid);
  }));

  byId("batch-cancel").addEventListener("click", () => { form.hidden = true; });
  form.addEventListener("submit", guard(form, status, async () => {
    const e = form.elements;
    const body = {...selected, observation: e.observation.value, observed_identifier: e.observed_identifier.value.trim(),
      reason: e.reason.value.trim(), observed_at: new Date(e.observed_at.value).toISOString()};
    if (e.scan_receipt_euid.value.trim()) body.scan_receipt_euid = e.scan_receipt_euid.value.trim();
    if (e.workflow_task_id.value.trim()) body.workflow_task_id = e.workflow_task_id.value.trim();
    if (body.observation === "processed") {
      const owner = await request(base + "/items/" + encodeURIComponent(body.item_euid));
      if (!owner.completion_receipt_euid) throw new Error("This item does not yet have a physical completion receipt.");
      body.completion_receipt_euid = owner.completion_receipt_euid;
    }
    const data = await command("/bench/batch-events", "Record bench observation", body);
    form.hidden = true;
    status.replaceChildren(objectLink(data.event_euid, "Recorded observation " + data.event_euid), copyReceipt(data.event_euid));
    await openBatch(data.batch_euid);
  }));
})();
