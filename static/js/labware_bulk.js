/* Every allocation and label uses the same owner command as a single object. */
window.BloomBulk = catalog => {
  "use strict";
  const {config, coordinates, request, objectLink, text, showError} = window.BloomAPI;
  const byId = id => document.getElementById("bulk-" + id);
  const form = byId("form"), create = byId("create"), fresh = byId("new");
  const preview = form.querySelector("button[type=submit]"), inputs = form.querySelector("fieldset");
  const results = byId("rows"), status = byId("status"), label = byId("label");
  const print = byId("print"), printStatus = byId("print-status"), options = print.elements;
  const actor = byId("labware").dataset;
  const storage = "bloom.allocate:" + JSON.stringify([actor.tenant, actor.operator]);
  const printStorage = storage + ":labelCopies";
  const printerApi = config.printing_api_base;
  let rows, issued, labelCopies;
  const describe = total => total.value + " " + total.unit;
  for (const item of catalog) {
    if (item.category === "container" && ["tube", "plate", "rack"].includes(item.type)) {
      const code = coordinates(item);
      form.elements.template_code.add(new Option(code, code));
    }
  }

  function render(data) {
    issued = [];
    results.replaceChildren();
    for (const row of data.rows) {
      const source = rows[row.row - 1];
      const line = text("li", source.name + " · " + row.status + " · ");
      if (row.preview) {
        const p = row.preview;
        line.append(p.positions + " fixed positions");
        if (p.planned_total) line.append(" · " + describe(p.planned_total) + " planned");
        if (p.labels) line.append(" · " + p.labels + " labels");
        if (p.addresses.length) {
          const details = text("details", "");
          details.append(text("summary", "Template addresses"), text("p", p.addresses.map(pos => pos.row + pos.column).join(", ")));
          line.append(details);
        }
      }
      else if (row.object) {
        line.append(objectLink(row.object.euid), " · ", objectLink(row.operation_receipt_euid, "Creation receipt"));
        issued.push({line, euid: row.object.euid, name: source.name});
      } else {
        const message = Array.isArray(row.detail) ? row.detail.map(d => d.msg).join(", ") : row.detail;
        line.append(text("span", message, "labware-error"));
      }
      results.append(line);
    }
  }

  function clearPreview() {
    rows = null;
    labelCopies = null;
    preview.disabled = false;
    results.replaceChildren();
    status.textContent = "";
    create.hidden = true;
  }
  form.addEventListener("input", clearPreview);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (preview.disabled) return;
    inputs.disabled = preview.disabled = create.hidden = true;
    try {
      rows = form.elements.names.value.split(/\r?\n/).filter(name => name.trim()).map(name => ({
        name: name.trim(), template_code: form.elements.template_code.value,
        workset_euid: form.elements.workset_euid.value.trim() || null,
        operation: "Create empty labware", operation_key: crypto.randomUUID()
      }));
      if (!rows.length) throw new Error("Enter one or more labware names.");
      const fields = form.elements, body = {rows};
      if (fields.amount.value || fields.unit.value || fields.basis.value) {
        if (!fields.amount.value || !fields.unit.value || !fields.basis.value) throw new Error("Specify the planned amount, unit and basis together.");
        body.planned_quantity = {value: fields.amount.valueAsNumber, unit: fields.unit.value, basis: fields.basis.value};
      }
      labelCopies = fields.copies.value ? fields.copies.valueAsNumber : null;
      if (labelCopies) body.label_copies = labelCopies;
      const data = await request(config.labware_api_base + "/objects/preview", {method: "POST", body});
      render(data);
      const errors = data.rows.filter(row => row.status === "rejected").length;
      const t = data.totals;
      status.textContent = [t.objects + " objects", t.positions + " fixed positions", t.addressed_positions + " addresses",
        t.planned_total && describe(t.planned_total) + " planned", t.labels && t.labels + " labels"].filter(Boolean).join(" · ") +
        (errors ? ". Edit rejected rows and preview again." : ". No objects created.");
      create.hidden = !config.can_write || !!errors;
    } catch (error) { showError(status, error); }
    finally { inputs.disabled = preview.disabled = false; }
  });

  function resume() {
    inputs.disabled = preview.disabled = true;
    create.hidden = false;
    create.disabled = false;
    create.textContent = "Resume with original keys";
    status.textContent = "Batch response missing. Some rows may have committed. Resume only this original request.";
    results.replaceChildren(...rows.map(row => text("li", [row.name, row.template_code, row.operation_key].join(" · "))));
  }
  create.addEventListener("click", async () => {
    create.disabled = inputs.disabled = preview.disabled = true;
    try {
      if (labelCopies) sessionStorage.setItem(printStorage, String(labelCopies));
      else sessionStorage.removeItem(printStorage);
      sessionStorage.setItem(storage, JSON.stringify(rows));
      const data = await request(config.lab_actions_api_base + "/objects/bulk", {method: "POST", body: {rows}});
      sessionStorage.removeItem(storage);
      sessionStorage.removeItem(printStorage);
      render(data);
      status.textContent = issued.length + " of " + rows.length + " rows issued or replayed. Use a new batch only for corrected rows.";
      create.hidden = true;
      fresh.hidden = false;
      label.hidden = !issued.length;
      print.querySelector("button[type=submit]").textContent = labelCopies
        ? "Request " + labelCopies * issued.length + " labels for " + issued.length + " objects"
        : "Request one label per successful row";
    } catch (error) {
      resume();
      status.append(" ", error.message);
    }
  });
  fresh.addEventListener("click", () => {
    form.reset();
    clearPreview();
    create.textContent = "Create labware";
    fresh.hidden = label.hidden = print.hidden = true;
    printStatus.textContent = "";
    create.disabled = inputs.disabled = label.disabled = print.querySelector("fieldset").disabled = false;
  });

  const reset = select => select.replaceChildren(new Option("Choose…", ""));
  label.addEventListener("click", async () => {
    label.disabled = true;
    try {
      const provider = await request(printerApi + "/status");
      printStatus.textContent = provider.message;
      if (!provider.dispatch_enabled) return;
      const [labs, profiles] = await Promise.all([request(printerApi + "/labs"), request(printerApi + "/label-profiles")]);
      [options.lab, options.label_zpl_style, options.printer_euid].forEach(reset);
      for (const lab of labs.labs) options.lab.add(new Option(lab, lab));
      for (const p of profiles.label_profiles) options.label_zpl_style.add(new Option(p.profile_name, p.profile_name));
      label.hidden = true;
      print.hidden = false;
    } catch (error) { showError(printStatus, error); }
    finally { label.disabled = false; }
  });
  options.lab.addEventListener("change", async () => {
    reset(options.printer_euid);
    const lab = options.lab.value;
    if (!lab) return;
    try {
      const data = await request(printerApi + "/printers?" + new URLSearchParams({lab}));
      if (data.lab !== options.lab.value) return;
      for (const p of data.printers) options.printer_euid.add(new Option(p.printer_name, p.printer_euid));
    } catch (error) { showError(printStatus, error); }
  });
  print.addEventListener("submit", async event => {
    event.preventDefault();
    const destination = Object.fromEntries(new FormData(print));
    print.querySelector("fieldset").disabled = fresh.disabled = true;
    let sent = 0;
    for (const item of issued) {
      const request_id = crypto.randomUUID();
      const job = text("a", "Label request " + request_id);
      job.href = printerApi + "/jobs/" + request_id + "?" + new URLSearchParams({euid: item.euid});
      item.line.append(" · ", job);
      try {
        const result = await request(printerApi + "/jobs", {method: "POST", body: {
          ...destination, euid: item.euid, request_id, label_fields: {alt_a: item.name},
          ...(labelCopies ? {copies: labelCopies} : {})
        }});
        const detail = text("details", "");
        detail.append(text("summary", "Provider response"), text("pre", JSON.stringify(result, null, 2), "labware-json"));
        item.line.append(detail);
        sent++;
      } catch (error) {
        item.line.append(text("span", " " + error.message, "labware-error"));
        break;
      }
    }
    printStatus.textContent = sent + " successful request responses out of " + issued.length +
      ". Physical printing is separate. On failure, review the original request before resubmitting.";
    fresh.disabled = false;
  });

  const pending = config.can_write && sessionStorage.getItem(storage);
  if (pending) {
    rows = JSON.parse(pending);
    const copies = sessionStorage.getItem(printStorage);
    if (copies !== null) labelCopies = Number(copies);
    resume();
  }
  else clearPreview();
};
