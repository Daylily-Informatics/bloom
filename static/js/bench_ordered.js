/* Operator decisions for verified sources, gDNA stock and physical Tube exit. */
"use strict";

window.BloomOrderedBench = function ({config, request, reads, byId, objectLink, message, field, input, choices,
  button, locationNode, sourceGuard, describe, openForm}) {
  const tenant = document.querySelector("[data-tenant]").dataset.tenant;
  const value = element => element.value.trim();
  const labels = {extraction: "extraction", quant: "gDNA quant"};
  function evidence() {
    const file = input("evidence", "Dewey file EUID"), revision = input("revision", "Exact file revision");
    const owner = choices("owner", {"": "Select the file owner", lab: "This lab tenant", global: "Global Dewey record"});
    owner.required = true;
    return {fields: [field("Supporting file", file), field("File revision", revision), field("Dewey record scope", owner)],
      read: () => ({target_euid: value(file), revision: value(revision), object_kind: "file",
        target_tenant_id: owner.value === "lab" ? tenant : null})};
  }
  function numeric(name, required = true) {
    const node = input(name, "", required); node.type = "number"; node.step = "any"; node.min = 0; return node;
  }
  function position(name) {
    const node = input(name, "A01"); node.pattern = "[A-Za-z][0-9]+";
    return {node, read() {
      const match = /^([A-Za-z])([0-9]+)$/.exec(value(node));
      if (!match) throw new Error("Enter a rack position such as A01.");
      return {row: match[1].toUpperCase(), column: match[2]};
    }};
  }
  function quantity(item) {
    const amount = item.available_amount;
    return amount?.state === "measured" ? amount.value + " " + amount.unit + " · " + amount.method : "Usable amount unknown";
  }
  function start(item) {
    const label = "Start " + labels[item.stage];
    openForm(label, [describe(item), locationNode(item.source_location), message(
      "Request one fulfillment Plan for this Test. Claim the material after its Plan adopts the verified picks.")], label,
    save => save(item.stage === "extraction" ? "extraction-starts" : "quant-starts", label, {item_euid: item.euid}));
  }
  function withdraw(item) {
    const disposition = choices("disposition", {cancelled: "Cancel this pick", abandoned: "Abandon this pick"});
    const reason = input("reason");
    openForm("Withdraw verified pick", [describe(item), field("Disposition", disposition), field("Reason", reason)], "Withdraw pick",
      save => save("withdrawals", "Withdraw verified pick", {item_euid: item.euid, disposition: disposition.value, reason: value(reason)}));
  }
  function select(item, role) {
    const name = role === "primary" ? "Use as primary" : "Keep as reserve";
    openForm(name, [describe(item), objectLink(item.fulfillment_source_material_euid), locationNode(item.fulfillment_source_location),
      message("Applies to " + item.source_selection.required_platforms.join(" and ") + " for this required input.")],
    name, save => save("source-selections", name, {item_euid: item.euid, role, expected_selection_revision: item.selection_revision}));
  }
  function measure(item) {
    const amount = numeric("value"), unit = choices("unit", {ng: "ng", uL: "µL"}), method = input("method", "How was this amount measured?");
    if (item.available_amount?.unit) unit.value = item.available_amount.unit;
    openForm("Record usable gDNA", [objectLink(item.fulfillment_source_material_euid), locationNode(item.fulfillment_source_location),
      message(quantity(item)), field("Measured amount", amount), field("Unit", unit), field("Measurement method", method)],
    "Record measurement", save => save("source-measurements", "Record measured usable gDNA", {
      portion_euid: item.fulfillment_source_material_euid, quantity: {value: Number(amount.value), unit: unit.value},
      method: value(method), expected_measurement_euid: item.available_amount?.receipt_euid || null}));
  }
  function rework(item) {
    const primary = item.source_selection.primary;
    const attempt = choices("attempt", Object.fromEntries(primary.library_attempts.map(x => [x.euid, x.platform + " · " + x.euid + " · " + x.state])));
    const reason = input("reason"), record = evidence();
    openForm("Record failed attempt and request rework", [describe(item), field("Library work", attempt), field("Reason", reason), ...record.fields],
      "Request rework", save => save("rework-requests", "Record failed library attempt", {
        item_euid: item.euid, expected_selection_revision: item.selection_revision, failed_work_item_euid: attempt.value,
        reason: value(reason), evidence: record.read()}));
  }
  function promote(item) {
    const primary = item.source_selection.primary, amount = primary.available_amount;
    const evidenceId = choices("failure", Object.fromEntries(primary.rework_euids.map(id => [id, id])));
    const required = numeric("required"), reason = input("reason");
    openForm("Promote reserve for rework", [describe(item), objectLink(primary.portion_euid, "Current primary"),
      message("Measured primary remainder: " + amount.value + " " + amount.unit), objectLink(item.fulfillment_source_material_euid, "New primary"),
      field("Failed attempt evidence", evidenceId), field("Amount needed (" + amount.unit + ")", required), field("Reason for promotion", reason)],
    "Authorize promotion", save => save("source-promotions", "Authorize reserve after measured insufficiency", {
      item_euid: item.euid, expected_selection_revision: item.selection_revision, reason: value(reason),
      failed_attempt_euid: evidenceId.value, primary_measurement_euid: amount.receipt_euid, required: {value: Number(required.value), unit: amount.unit}}));
  }
  function store(item) {
    const current = item.fulfillment_source_location;
    const tube = input("tube", current.holder_type === "well" ? "Scan an empty movable tube" : "Scan the source tube");
    const rack = input("rack", "Scan the designated storage rack"), slot = position("storage_position");
    openForm("Place gDNA in storage", [describe(item), locationNode(current), message(quantity(item)),
      field("Storage tube", tube), field("Storage rack", rack), field("Rack position", slot.node)],
    "Record storage", async save => {
      const scanned = value(tube);
      const location = await request(reads + "/storage-tubes/" + encodeURIComponent(scanned) + "/location");
      return save("gdna-storage", "Store gDNA portion", {item_euid: item.euid, tube_euid: scanned, rack_euid: value(rack),
        position: slot.read(), expected_source_location: sourceGuard(current), measurement_euid: item.available_amount.receipt_euid,
        expected_tube_placement_euid: location.placement_euid});
    });
  }
  function retrieve(item) {
    const source = item.fulfillment_source_location;
    const tube = input("tube", "Scan stored tube"), rack = input("rack", "Scan storage rack"), at = position("from");
    const destination = input("working_rack", "Scan a working rack"), to = position("to"), reason = input("reason");
    openForm("Retrieve gDNA", [locationNode(source), field("Scanned tube", tube), field("Scanned storage rack", rack),
      field("Storage position", at.node), field("Working rack", destination), field("Working position", to.node), field("Reason", reason)],
    "Record retrieval", save => save("gdna-retrievals", "Retrieve stored gDNA", {item_euid: item.euid, tube_euid: value(tube),
      rack_euid: value(rack), position: at.read(), expected_tube_placement_euid: source.position_lineage_euid,
      destination_rack_euid: value(destination), destination_position: to.read(), reason: value(reason)}));
  }
  function exitTube(item) {
    const kind = choices("scan_type", {euid: "Bloom EUID", external: "Issuer-qualified printed label"});
    const scan = input("scan", "Scan the original tube"), ns = input("namespace"), idtype = input("label_type", "barcode");
    idtype.value = "barcode";
    const issuer = field("Label issued by", ns), flavor = field("Identifier kind", idtype);
    function scanFields() { issuer.hidden = flavor.hidden = ns.disabled = idtype.disabled = kind.value !== "external"; }
    kind.addEventListener("change", scanFields); scanFields();
    const how = choices("disposition", item.tube_exit.receiving_referral
      ? {"": "Select physical outcome", destroyed: "Destroyed"}
      : {stored: "Stored", transferred: "Transferred", destroyed: "Destroyed"});
    how.required = true;
    const dest = input("destination"), destination = field("Recorded destination or location", dest), reason = input("reason");
    function destinationFields() { destination.hidden = dest.disabled = !how.value || how.value === "destroyed"; }
    how.addEventListener("change", destinationFields); destinationFields();
    openForm("Record original BioSpecimen Tube exit", [objectLink(item.tube_exit.tube_euid), field("Identifier to scan", kind),
      field("Scanned tube identifier", scan), issuer, flavor, field("Disposition", how), destination, field("Reason", reason)],
    "Record physical exit", save => save("biospecimen-exits", "Record original BioSpecimen Tube exit", {
      item_euid: item.euid, disposition: how.value, reason: value(reason),
      ...(how.value === "destroyed" ? {} : {destination: value(dest)}),
      ...(kind.value === "euid" ? {scanned_tube_euid: value(scan)} : {scanned_identifier: {namespace: value(ns), kind: value(idtype), value: value(scan)}})}));
  }
  function decision(item) {
    const info = item.tube_exit;
    const options = {general: "General original tube policy"};
    for (const test of info.tests) options[test.intent_euid] = "Test " + test.atlas_test_euid;
    const target = choices("applies_to", options), rule = input("rule"), rev = input("rule_rev"), reasonFile = evidence();
    const result = choices("decision", {pending: "Pending", allow: "Allow", deny: "Deny"});
    const expiry = input("expires", "", false); expiry.type = "datetime-local";
    function showRule() {
      const pins = info.tests.find(t => t.intent_euid === target.value)?.required_rules || [];
      rule.value = pins.length === 1 ? pins[0].key : ""; rev.value = pins.length === 1 ? pins[0].revision : "";
    }
    target.addEventListener("change", showRule);
    openForm("Record destruction decision", [objectLink(info.tube_euid), field("Decision applies to", target),
      field("Rule identifier", rule), field("Rule revision", rev), field("Decision", result), field("Valid until (optional, local time)", expiry), ...reasonFile.fields],
    "Record decision", save => {
      const intent = target.value === "general" ? null : target.value;
      const previous = info.decisions.find(d => (d.intent_euid || null) === intent && d.rule_key === value(rule));
      return save("destruction-decisions", "Record destruction policy decision", {tube_euid: info.tube_euid, scope: intent ? "test" : "general",
        intent_euid: intent, rule_key: value(rule), rule_revision: value(rev), outcome: result.value, evidence: reasonFile.read(),
        expected_previous_euid: previous?.receipt_euid || null, expires_at: expiry.value ? new Date(expiry.value).toISOString() : null});
    });
  }
  const designate = byId("designate-storage");
  if (designate) designate.addEventListener("click", () => {
    const rack = input("rack", "Scan the storage rack EUID");
    openForm("Designate gDNA storage rack", [field("Rack", rack)], "Designate rack",
      save => save("storage-racks", "Designate gDNA storage rack", {rack_euid: value(rack)}));
  });
  function show(item, actions, state) {
    function action(label, fn) { if (config.can_write) actions.append(button(label, () => fn(item))); }
    if (item.origin === "atlas_verification" && item.state === "ready" && item.fulfillment?.state !== "adopted") {
      if (item.fulfillment?.state === "waiting") {
        action("Start " + labels[item.stage], start); action("Withdraw pick", withdraw);
      } else if (item.fulfillment?.state === "requested") {
        state.append(message("Start requested · awaiting Plan"));
      }
    }
    const selection = item.source_selection, role = item.fulfillment_source_role;
    if (item.stage === "quant" && selection && item.state === "completed" && item.qc_state === "pass") {
      state.append(message(role ? "Selected " + role : "Awaiting source selection"), message(quantity(item)));
      if (!selection.primary && role !== "primary") action("Use as primary", i => select(i, "primary"));
      if (!role) action("Keep as reserve", i => select(i, "reserve"));
      action("Record usable amount", measure);
      if (role === "primary" && selection.primary?.library_attempts.length) action("Request rework", rework);
      if (role === "reserve" && selection.primary?.rework_euids.length && selection.primary.available_amount?.state === "measured") action("Promote reserve", promote);
    }
    if (item.stage === "gdna_storage") {
      state.append(message(quantity(item)));
      if (role) state.append(message("Source role: " + role));
      if (item.state === "ready") action("Place in storage", store);
      if (["ready", "awaiting_measurement", "exhausted", "stored", "retrieved"].includes(item.state)) action("Record usable amount", measure);
      if (item.state === "stored") action("Retrieve for work", retrieve);
    }
    if (item.stage === "biospecimen_exit") {
      const exit = item.tube_exit;
      if (exit.referral_reason) state.append(message("Receiving referral · " + exit.referral_reason));
      if (exit.referral_review) state.append(message("Destruction review · " + exit.referral_review));
      if (exit.held) state.append(message("Receiving hold · release the hold before physical exit"));
      for (const t of item.tube_exit.tests) state.append(message("Test " + t.atlas_test_euid));
      if (item.disposition) state.append(message(item.disposition + (item.destination ? " · " + item.destination : "")));
      for (const restriction of item.tube_exit.source_preservation.active_restrictions) {
        state.append(message("Preserve for failed quant " + restriction.failed_quant_euid));
      }
      for (const d of item.tube_exit.decisions) state.append(message(d.rule_key + " " + d.rule_revision + " · " + d.outcome));
      if (item.state === "ready") {
        if (!exit.held && (!exit.receiving_referral || exit.referral_review === "authorized")) {
          action("Scan tube and record exit", exitTube);
        }
        if (config.can_admin) actions.append(button("Record destruction decision", () => decision(item)));
      }
    }
  }
  return {show};
};
