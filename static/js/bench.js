/* Bloom owns physical picks. Plan work and manual requests share the same bench actions. */
(() => {
  "use strict";
  const {config, request, text, objectLink, showError} = window.BloomAPI;
  const byId = id => document.getElementById(id);
  const reads = config.labware_api_base + "/bench";
  const writes = config.lab_actions_api_base + "/bench";
  const filters = byId("bench-filters");
  const selectedItem = new URLSearchParams(window.location.search).get("item");
  const rows = byId("bench-rows");
  const status = byId("bench-status");
  const operator = document.querySelector("[data-operator]").dataset.operator;
  const selection = new Map();
  const addresses = new Map();
  const sheetRows = new Map();
  const workStages = {extraction: "Extraction", quant: "gDNA quant", library_prep: "Library preparation"};
  const stages = {...workStages, gdna_storage: "gDNA storage", biospecimen_exit: "Original BioSpecimen Tube exit"};
  const platforms = {ILMN: "Illumina", ONT: "ONT", ULTIMA: "Ultima"};
  let nextCursor, generation = 0, dialogAction, submitting = false, sheetGeneration = 0;

  function message(value) { return text("small", value, "text-muted"); }
  function field(label, element) {
    const wrapper = text("label", label);
    wrapper.append(element);
    return wrapper;
  }
  function input(name, hint = "", required = true) {
    const node = document.createElement("input");
    node.name = name; node.placeholder = hint; node.required = required; node.autocomplete = "off";
    return node;
  }
  function choices(name, options) {
    const node = document.createElement("select"); node.name = name;
    for (const [key, name] of Object.entries(options)) node.add(new Option(name, key));
    return node;
  }
  function button(label, handler) {
    const node = text("button", label, "btn btn-outline btn-sm");
    node.type = "button"; node.addEventListener("click", handler); return node;
  }
  function cell(tr, value) {
    const td = document.createElement("td");
    if (value instanceof Node) td.append(value);
    else if (value != null) td.textContent = value;
    tr.append(td);
    return td;
  }
  function position(pos) { return pos && pos.row != null && pos.column != null ? pos.row + String(pos.column) : ""; }
  function locationNode(loc) {
    const span = document.createElement("span");
    span.className = "bench-ids";
    if (!loc?.holder_euid) { span.textContent = "Holder unresolved"; return span; }
    if (loc.container_euid) {
      span.append(objectLink(loc.container_euid), document.createTextNode(" " + (position(loc.position) || "Position unassigned")), document.createElement("br"));
    }
    span.append(objectLink(loc.holder_euid));
    return span;
  }
  function sourceGuard(loc) {
    return {holder_euid: loc.holder_euid, placement_lineage_euid: loc.placement_lineage_euid,
      position_lineage_euid: loc.position_lineage_euid};
  }
  function describe(item) {
    const span = text("span", stages[item.stage] + (item.platform ? " · " + platforms[item.platform] : ""));
    const origin = item.atlas_test_euid ? "Test " + item.atlas_test_euid :
      ({atlas_receiving: "Atlas receiving", bench_disposition: "Physical disposition", deviation: "Deviation", research: "R&D"})[item.origin] || item.origin;
    span.append(message(origin));
    if (item.reason) span.append(message(item.reason));
    return span;
  }
  function rowFor(item) {
    const tr = document.createElement("tr");
    const pick = cell(tr);
    const reservedElsewhere = Boolean(item.reservation && item.reservation.item_euid !== item.euid);
    if (item.stage === "library_prep" && ["ready", "claimed"].includes(item.state) && !reservedElsewhere) {
      const box = document.createElement("input");
      box.type = "checkbox"; box.checked = selection.has(item.euid);
      box.setAttribute("aria-label", "Add " + (item.atlas_test_euid || item.work_key) + " to the pick sheet");
      box.addEventListener("change", () => {
        if (box.checked) selection.set(item.euid, item);
        else { selection.delete(item.euid); addresses.delete(item.euid); }
        updateSelection();
      });
      pick.append(box);
    }
    cell(tr, locationNode(item.source_location));
    const material = cell(tr, item.source_material_euid ? objectLink(item.source_material_euid) : "No material recorded");
    if (item.qc_decision_euid) material.append(document.createElement("br"), objectLink(item.qc_decision_euid, "Quant decision"));
    const work = cell(tr, describe(item));
    if (!selectedItem) {
      const link = text("a", "Open pick " + item.euid);
      link.href = "/bench?" + new URLSearchParams({item: item.euid});
      work.append(document.createElement("br"), link);
    }
    const stateCell = cell(tr, item.assigned_to ? item.state + " · " + item.assigned_to : item.state);
    if (item.stage_reason) stateCell.append(message(item.stage_reason.replaceAll("_", " ")));
    if (reservedElsewhere) stateCell.append(message("Source portion reserved by " + item.reservation.assigned_to));
    if (item.completed_operation_key && item.completion_receipt_euid) {
      stateCell.append(document.createElement("br"), objectLink(item.completion_receipt_euid, "Completion receipt"));
    }
    const actions = cell(tr);
    if (Object.hasOwn(workStages, item.stage)) queues.show(item, stateCell, actions);
    if (config.can_write && Object.hasOwn(workStages, item.stage)) {
      actions.append(button("Add to roster", () => {
        document.dispatchEvent(new CustomEvent("bloom:roster-pick", {detail: item}));
      }));
    }
    const physicalQueue = item.stage === "gdna_storage" || item.stage === "biospecimen_exit";
    const needsStart = item.origin === "atlas_verification" && item.fulfillment?.state !== "adopted";
    ordered.show(item, actions, stateCell);
    if (!physicalQueue && !needsStart && config.can_write && item.state === "ready" && item.source_location?.holder_euid && !reservedElsewhere && queues.canClaim(item)) {
      actions.append(button("Claim", () => claimItem(item)));
    }
    if (!physicalQueue && config.can_write && item.state === "claimed" && item.assigned_to === operator) {
      if (item.stage !== "quant") actions.append(button(item.stage === "extraction" ? "Record extraction" : "Record library prep",
        () => transferItem(item)));
      else if (item.source_location.plate_euid || item.source_location.holder_type === "tube") {
        actions.append(button(item.quant_input ? "Change quant file" : "Select quant file", () => quantFile(item)));
        if (item.qc_decision_evidence?.length && item.quant_input)
          actions.append(button("Apply recorded decision", () => acknowledgeQuant(item)));
      }
      actions.append(button("Release claim", () => releaseItem(item)));
    }
    if (item.output_material_euid) actions.append(objectLink(item.output_material_euid, "Output portion"));
    return tr;
  }

  async function loadPage(append) {
    const version = ++generation;
    const stage = filters.elements.stage.value;
    byId("bench-platform").hidden = stage !== "library_prep";
    const query = new URLSearchParams({stage, limit: "50"});
    const queue = filters.elements.queue_euid.value;
    if (queue) query.set("queue_euid", queue);
    if (filters.elements.state.value) query.set("state", filters.elements.state.value);
    if (stage === "library_prep" && filters.elements.platform.value) query.set("platform", filters.elements.platform.value);
    if (append && nextCursor) query.set("cursor", nextCursor);
    if (!append) rows.replaceChildren();
    byId("bench-more").disabled = true;
    status.textContent = "Loading bench work…";
    try {
      if (selectedItem) {
        const item = await request(reads + "/items/" + encodeURIComponent(selectedItem));
        if (version !== generation) return;
        rows.replaceChildren(rowFor(item));
        status.textContent = "Bench item " + item.euid;
        return;
      }
      const [page, catalog] = await Promise.all([request(reads + "/items?" + query),
        !append && Object.hasOwn(workStages, stage) ? request(reads + "/queues?" + new URLSearchParams({stage})) : null]);
      if (version !== generation) return;
      if (!append) queues.options(catalog, queue);
      for (const item of page.items) rows.append(rowFor(item));
      nextCursor = page.next_cursor;
      byId("bench-more").hidden = !nextCursor;
      status.textContent = rows.children.length ? rows.children.length + " work items shown" : "No work items match this selection.";
    } catch (error) {
      if (version !== generation) return;
      byId("bench-more").hidden = true;
      status.textContent = "Could not load bench work. " + error.message;
    } finally { if (version === generation) byId("bench-more").disabled = false; }
  }

  function hidePreview() { ++sheetGeneration; sheetRows.clear(); byId("pick-preview").hidden = true; }
  function updateSelection() {
    hidePreview();
    byId("pick-panel").hidden = !selection.size;
    const container = byId("pick-assignments");
    container.replaceChildren();
    for (const item of selection.values()) {
      const address = input("address", "e.g. A01");
      address.pattern = "[A-Za-z][0-9]+"; address.value = addresses.get(item.euid) || "";
      address.addEventListener("input", () => { addresses.set(item.euid, address.value); hidePreview(); });
      container.append(field((item.atlas_test_euid || item.work_key) + " · " + item.source_material_euid + " → well", address));
    }
  }
  function clearSelection() { selection.clear(); addresses.clear(); updateSelection(); }

  async function preview(event) {
    event.preventDefault();
    hidePreview();
    const version = sheetGeneration;
    const form = byId("pick-form");
    const plate = form.elements.plate.value.trim();
    const assignments = [...selection.keys()].map(id => {
      const match = /^([a-z])(\d+)$/i.exec((addresses.get(id) || "").trim());
      if (!match) throw new Error("Enter a destination well for every selected portion.");
      return {item_euid: id, row: match[1].toUpperCase(), column: match[2]};
    });
    const result = await request(reads + "/pick-sheet", {method: "POST",
      body: {item_euids: [...selection.keys()], destination_plate_euid: plate, assignments}});
    if (version !== sheetGeneration) return;
    const target = byId("pick-output");
    target.replaceChildren(text("p", "Destination " + plate));
    const tab = document.createElement("table"); tab.className = "bench-table";
    const header = tab.createTHead().insertRow();
    for (const name of ["Pick from", "Portion", "Requested work", "Place in well", "Pick status"]) {
      const th = text("th", name); th.scope = "col"; header.append(th);
    }
    const body = tab.createTBody();
    for (const item of result.items) {
      const tr = body.insertRow();
      cell(tr, locationNode(item.source_location)); cell(tr, objectLink(item.source_material_euid)); cell(tr, describe(item));
      const dest = item.destination;
      cell(tr, objectLink(dest.well_euid, position(dest.position) + " · " + dest.well_euid));
      const actions = cell(tr);
      sheetRows.set(item.euid, {actions, destination: dest});
      updateSheetAction(item);
    }
    target.append(tab); byId("pick-preview").hidden = false;
  }
  function updateSheetAction(item) {
    const row = sheetRows.get(item.euid);
    if (!row) return;
    row.actions.replaceChildren(text("span", item.state));
    if (config.can_write && item.state === "ready" && queues.canClaim(item)) {
      const claim = button("Claim for this pick", () => claimItem(item)); claim.classList.add("bench-screen"); row.actions.append(claim);
    } else if (config.can_write && item.state === "claimed" && item.assigned_to === operator) {
      const record = button("Record this well", () => transferItem(item, row.destination));
      record.classList.add("bench-screen"); row.actions.append(record);
    } else if (item.completion_receipt_euid) {
      row.actions.append(document.createElement("br"), objectLink(item.completion_receipt_euid, "Receipt"));
    }
  }

  function openForm(title, nodes, label, perform) {
    const directory = new Map();
    function command(route, operation, data) {
      const body = {operation, ...data};
      const identity = JSON.stringify([route, body]);
      if (!directory.has(identity)) directory.set(identity, "bench-ui:" + crypto.randomUUID());
      return request(writes + "/" + route, {method: "POST", body: {...body, operation_key: directory.get(identity)}});
    }
    dialogAction = perform ? () => perform(command) : null;
    byId("bench-dialog-title").textContent = title;
    byId("bench-fields").replaceChildren(...nodes);
    byId("dialog-status").replaceChildren();
    byId("bench-save").textContent = label;
    byId("bench-save").hidden = !perform;
    byId("bench-save").disabled = false;
    byId("bench-dialog").showModal();
  }
  function claimItem(item) {
    openForm("Claim " + stages[item.stage], [describe(item), locationNode(item.source_location),
      message(item.available_amount?.state === "measured" ? "Measured amount: " + item.available_amount.value + " " + item.available_amount.unit : "Usable amount has not been recorded.")],
    "Claim portion", save => save("claims", "Claim bench portion", {item_euid: item.euid,
      ...(item.queue_assignment ? {queue_assignment_euid: item.queue_assignment.receipt_euid} : {}),
      expected_location: sourceGuard(item.source_location)}));
  }
  function releaseItem(item) {
    const reason = input("reason");
    openForm("Release bench claim", [describe(item), field("Reason", reason)], "Release claim",
      save => save("releases", "Release bench portion", {item_euid: item.euid,
        claim_euid: item.reservation.claim_euid, reason: reason.value.trim()}));
  }
  function quantFile(item) {
    const previous = item.quant_input;
    const tube = item.source_location.holder_type === "tube";
    const euid = input("file", "Dewey file EUID"), revision = input("revision", "File version or location revision");
    const spec = input("target_euid_spec_version", "euid_spec_version from the Dewey receipt");
    spec.pattern = ".*\\S.*";
    const tenant = document.querySelector("[data-tenant]").dataset.tenant;
    euid.addEventListener("input", () => {
      spec.value = revision.value = scope.value = "";
      euid.setCustomValidity("");
    });
    const scope = choices("scope", {"": "Select file scope", lab: "This lab tenant", global: "Global Dewey record"});
    scope.required = true;
    // Accept an owner receipt without retaining the clipboard contents or any URLs.
    euid.addEventListener("paste", event => {
      const value = event.clipboardData.getData("text/plain").trim();
      if (!value.startsWith("{")) return;
      event.preventDefault();
      try {
        const record = JSON.parse(value);
        const rev = record.version_id ?? record.location_revision;
        if (![record.artifact_euid, record.euid_spec_version].every(v => typeof v === "string" && v.trim())
            || !(typeof rev === "string" && rev.trim() || Number.isInteger(rev) && rev > 0)
            || !(record.tenant_id === null || record.tenant_id === tenant && tenant)) {
          throw new Error();
        }
        euid.value = record.artifact_euid;
        spec.value = record.euid_spec_version;
        revision.value = String(rev);
        scope.value = record.tenant_id === null ? "global" : "lab";
      } catch {
        euid.value = spec.value = revision.value = scope.value = "";
        euid.setCustomValidity("Paste a complete Dewey receipt for this scope or enter the file fields.");
        euid.reportValidity();
        return;
      }
      euid.setCustomValidity("");
    });
    const addressColumn = input(tube ? "tube_euid_column" : "position_column", tube ? "Column containing the tube EUID" : "Column containing the well address");
    const valueColumn = input("value_column", "Column containing the concentration");
    const wellColumn = input("well_euid_column", "Optional", false);
    const portionColumn = input("gdna_euid_column", tube ? "Column containing the gDNA portion EUID" : "Optional", tube);
    const unit = input("unit", "Unit recorded by the instrument");
    if (previous) {
      euid.value = previous.quant_file.target_euid; revision.value = previous.quant_file.revision;
      if (previous.quant_file.target_euid_spec_version) spec.value = previous.quant_file.target_euid_spec_version;
      scope.value = previous.quant_file.target_tenant_id == null ? "global" : "lab";
      addressColumn.value = tube ? previous.tube_euid_column : previous.position_column; valueColumn.value = previous.value_column;
      unit.value = previous.unit; wellColumn.value = previous.well_euid_column || "";
      portionColumn.value = previous.gdna_euid_column || "";
    }
    openForm("Select quant CSV registered in Dewey", [locationNode(item.source_location),
      message("Paste a Dewey upload receipt in File to fill the identity, scope and revision together."),
      field("File", euid), field("EUID specification version", spec),
      field("Revision", revision), field("Dewey scope", scope), field(tube ? "Tube EUID column" : "Well address column", addressColumn),
      field("Concentration column", valueColumn), field("Measurement unit", unit),
      ...(tube ? [] : [field("Well EUID column (optional)", wellColumn)]),
      field(tube ? "gDNA portion EUID column" : "gDNA portion EUID column (optional)", portionColumn)],
    "Submit for decision", save => save("quant-inputs", "Select quant file for bench decision", {
      item_euid: item.euid,
      quant_file: {target_euid: euid.value.trim(), target_euid_spec_version: spec.value.trim(),
        revision: revision.value.trim(), object_kind: "file",
        target_tenant_id: scope.value === "lab" ? tenant : null},
      ...(tube ? {tube_euid: item.source_location.holder_euid, tube_euid_column: addressColumn.value.trim()}
        : {plate_euid: item.source_location.plate_euid, position_column: addressColumn.value.trim(),
           well_euid_column: wellColumn.value.trim() || null}),
      value_column: valueColumn.value.trim(), unit: unit.value.trim(), gdna_euid_column: portionColumn.value.trim() || null,
      supersedes_input_receipt_euid: previous?.input_receipt_euid || null}));
  }
  function acknowledgeQuant(item) {
    openForm("Apply recorded quant decision", [describe(item), locationNode(item.source_location),
      objectLink(item.qc_decision_euid, "View recorded " + item.qc_state + " decision")],
    "Apply decision", save => save("quant-acknowledgements", "Acknowledge recorded quant", {item_euid: item.euid}));
  }
  function transferItem(item, plannedDestination = null) {
    const output = input("destination", "Scan the destination well EUID");
    if (plannedDestination) { output.value = plannedDestination.well_euid; output.readOnly = true; }
    const eluate = input("eluate", "Scan the movable eluate tube");
    const fields = [describe(item), locationNode(item.source_location)];
    if (item.stage === "extraction") fields.push(field("Eluate tube", eluate));
    fields.push(field(item.stage === "extraction" ? "Destination gDNA well" : "Destination library well", output));
    let stockFields = () => ({});
    let usedQuantity = () => ({});
    if (item.stage === "library_prep") {
      const mode = choices("index_mode", {use_stock: "Apply index from a scanned stock plate",
        intermediate: "Record an unindexed intermediate"});
      const scanner = window.BloomLibraryBench.stockScanner({platform: item.platform, selectWell: true});
      const note = message("An unindexed library can receive its index later. It cannot enter a sequencing pool yet.");
      note.hidden = true;
      mode.addEventListener("change", () => {
        scanner.element.hidden = mode.value === "intermediate";
        note.hidden = mode.value !== "intermediate";
      });
      fields.push(field("Index application", mode), scanner.element, note);
      const amount = item.available_amount;
      if (amount?.state === "measured") {
        const usage = input("consumed", "Optional", false);
        usage.type = "number"; usage.step = "any"; usage.min = 0; usage.max = amount.value;
        fields.push(field("Amount used (" + amount.unit + ")", usage));
        usedQuantity = () => usage.value === "" ? {} : {consumed_quantity: {value: Number(usage.value), unit: amount.unit}};
      }
      stockFields = () => mode.value === "use_stock" ? scanner.use() : {};
    }
    openForm("Record " + stages[item.stage].toLowerCase(), fields, "Record physical work", save =>
      save("transfers", "Record bench " + item.stage, {item_euid: item.euid,
        claim_euid: item.reservation.claim_euid, destination_holder_euid: output.value.trim(),
        ...(item.stage === "extraction" ? {eluate_holder_euid: eluate.value.trim()} : {}),
        ...stockFields(), ...usedQuantity()}));
  }
  function manualForm() {
    const origin = choices("origin", {research: "R&D", deviation: "Deviation"});
    const stage = choices("stage", workStages), platform = choices("platform", platforms);
    const platformField = field("Platform", platform); platformField.hidden = true;
    stage.addEventListener("change", () => { platformField.hidden = stage.value !== "library_prep"; });
    const source = input("portion", "Scan the source material EUID"), reason = input("reason", "What work is needed?");
    const workKey = "manual-work:" + crypto.randomUUID();
    openForm("Add manual bench work", [field("Origin", origin), field("Stage", stage), platformField,
      field("Source portion", source), field("Reason", reason)], "Add bench work", save =>
      save("items", "Request manual bench work", {work_key: workKey, origin: origin.value, stage: stage.value,
        ...(stage.value === "library_prep" ? {platform: platform.value} : {}), source_material_euid: source.value.trim(), reason: reason.value.trim()}));
  }
  const ordered = window.BloomOrderedBench({config, request, reads, byId, text, message, objectLink, field, input, choices,
    button, locationNode, sourceGuard, describe, openForm});
  const queues = window.BloomBenchQueues({config, request, reads, byId, text, message, objectLink,
    field, input, choices, button, describe, openForm, showError, filters, status, workStages, platforms, clearSelection});
  byId("bench-editor").addEventListener("submit", async event => {
    event.preventDefault();
    if (submitting || !dialogAction) return;
    submitting = true; byId("bench-save").disabled = true; byId("bench-cancel").disabled = true;
    try {
      const receipt = await dialogAction();
      byId("bench-dialog").close();
      if (receipt.item) updateSheetAction(receipt.item);
      await loadPage(false);
      if (receipt.operation_receipt_euid) status.append(document.createTextNode(" · "), objectLink(receipt.operation_receipt_euid, "Saved receipt"));
    } catch (error) { showError(byId("dialog-status"), error); }
    finally { submitting = false; byId("bench-save").disabled = false; byId("bench-cancel").disabled = false; }
  });
  byId("bench-dialog").addEventListener("cancel", e => { if (submitting) e.preventDefault(); });
  byId("bench-cancel").addEventListener("click", () => byId("bench-dialog").close());
  byId("manual-open")?.addEventListener("click", manualForm);
  filters.addEventListener("submit", e => { e.preventDefault(); clearSelection(); loadPage(false); });
  filters.addEventListener("change", event => {
    if (event.target === filters.elements.stage) {
      filters.elements.queue_euid.value = "";
      filters.elements.state.value = filters.elements.stage.value === "gdna_storage" ? "" : "ready";
    }
    clearSelection(); loadPage(false);
  });
  byId("bench-more").addEventListener("click", () => loadPage(true));
  byId("pick-clear").addEventListener("click", () => { clearSelection(); for (const box of rows.querySelectorAll("input[type=checkbox]")) box.checked = false; });
  byId("pick-form").elements.plate.addEventListener("input", hidePreview);
  byId("pick-form").addEventListener("submit", e => preview(e).catch(error => { status.textContent = error.message; }));
  byId("pick-print").addEventListener("click", () => window.print());
  if (selectedItem) {
    filters.hidden = true;
    byId("bench-single-item").hidden = false;
    byId("bench-reload-item").addEventListener("click", () => loadPage(false));
  }
  loadPage(false);
})();
