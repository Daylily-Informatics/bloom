/* Editors are derived from the published OpenAPI document and persisted catalog. */
(() => {
  "use strict";
  const {config, request, text, objectLink, showResult, showError, coordinates} = window.BloomAPI;
  const select = document.getElementById("action-select"), form = document.getElementById("labware-action-form"), fields = document.getElementById("action-fields"), result = document.getElementById("action-result");
  const submit = document.getElementById("action-submit"), fresh = document.getElementById("action-new"), preview = document.getElementById("action-request");
  const specs = [
    {id:"collection-tubes", title:"Create collection tube", description:"Create an empty tube or a tube with one initial specimen portion. Record physical identifiers and what is written on the tube.", path:"collection-tubes"},
    {id:"objects", title:"Create labware or equipment", description:"Create a plate, rack, tube, flowcell or sequencer. The native template creates its permanent wells or rack slots.", path:"objects"},
    {id:"materials", title:"Fill an empty holder", description:"Create a material portion with exactly one owning tube, well or flowcell. Use transfers when the portion is derived from existing material.", path:"materials"},
    {id:"transfers", title:"Transfer, extract, prepare or pool", description:"Create a new destination portion derived from every selected source holder. Both material and container provenance are recorded. Existing QC gates apply.", path:"transfers"},
    {id:"placements", title:"Place or move a tube", description:"Move the whole tube into a permanent rack slot. Leave position null only for an unassigned rack. Supply the current placement edge, or explicitly null for an unracked tube.", path:"placements"},
    {id:"storage-placements", title:"Place or move a container into storage", description:"Move a tube, bottle, rack, plate or box into an unpositioned box or freezer. All internal contents retain their identities. Supply the active placement edge, or null for an unplaced container.", path:"storage-placements"},
    {id:"qc-results", title:"Record a QC result", description:"Attach a pass/fail decision and measurement fields to the filled well and its material portion.", path:"qc-results"},
    {id:"index-associations", title:"Associate an index or barcode reagent", description:"Connect the filled reagent well to the filled library well and the reagent portion to the library portion. Index/barcode identity is recorded on the reagent.", path:"index-associations"},
    {id:"runs", title:"Register a sequencing run", description:"Choose the instrument and the pool for each flowcell, chip or wafer. After setup, record each actual carrier load at the bench.", path:"runs"},
    {id:"workset", title:"Create a workset", description:"Create a named organizational workset. Add its members with the next operation.", path:"objects"},
    {id:"workset-members", title:"Add workset members", description:"Record native membership edges to the existing workset. Membership is separate from biological provenance.", path:"workset-members"},
    {id:"external-references", title:"Attach a cross-service reference", description:"Attach an explicit owning-service object identity through a canonical native reference and assertion edge. Supply its tenant scope and evidence.", path:"external-references"},
    {id:"identifier-references", title:"Attach an external identifier", description:"Record a tenant-scoped identifier owned by another system, with its explicit namespace, kind and evidence. This does not create or change anything in that system.", path:"identifier-references"},
    {id:"properties", title:"Correct properties or status", description:"Apply a revision-guarded change with a correction reason. Physical geometry, ownership and provenance change through their dedicated operations.", path:"properties"},
    {id:"print", title:"Submit a label request", description:"Printing is currently disabled. Bloom accepts this request successfully without sending or queuing a print job. Barcode identity remains the persisted Bloom EUID.", path:"jobs", printing:true}
  ];
  const hints = {
    operation_key:"Identifies this native operation. Keep the same value and payload when retrieving or retrying that operation; choose New operation for a distinct action.",
    operation:"Human-readable operation label used in native history and replay.",
    workset_euid:"Optional existing workset receiving the operation’s output objects.",
    expected_current_placement_euid:"The currently active rack or storage placement edge EUID, or null for an object with no active placement.",
    expected_revision:"The revision returned by the authorized object read. A conflicting edit is rejected by the API.",
    clear_paths:"Explicit property paths to remove, one per line. Example: an existing metadata field path.",
    target_tenant_id:"Use the owning service’s actual tenant UUID, or explicitly null only for a global target.",
    properties:"Additional JSON properties. Authoritative relationships are recorded by the operation, not by copied EUID fields.",
    tube_written_details:"JSON transcription of the label or handwriting, including patient-identifying details when authorized.",
    measurement:"Assay and pass/fail decision are required. Add numeric measurements and units in Additional fields.",
    position:"Fixed slot address: row letter and column label. Select null for the unassigned rack’s multiple-occupant slot."
  };
  let openapi, catalog = [], current, editor, serial = 0, busy = false;
  function schema(raw) {
    if (raw.$ref) {
      if (!raw.$ref.startsWith("#/")) throw new Error("The form requires a local published schema reference");
      let value = openapi;
      raw.$ref.slice(2).split("/").forEach(part => { value = value[part.replace(/~1/g,"/").replace(/~0/g,"~")]; });
      if (!value) throw new Error("Published request schema is unavailable");
      return schema({...value, ...Object.fromEntries(Object.entries(raw).filter(([key]) => key !== "$ref"))});
    }
    if (raw.anyOf) {
      const options = raw.anyOf.map(schema), nonnull = options.filter(item => item.type !== "null");
      if (nonnull.length === 1) return {...nonnull[0], ...Object.fromEntries(Object.entries(raw).filter(([key]) => key !== "anyOf")), nullable:options.some(item => item.type === "null")};
      if (nonnull.every(item => ["string","integer"].includes(item.type))) return {...raw, type:"string", nullable:options.some(item => item.type === "null")};
      throw new Error("The published union requires a dedicated form: " + JSON.stringify(raw));
    }
    if (Array.isArray(raw.type)) return {...raw, type:raw.type.find(type => type !== "null"), nullable:raw.type.includes("null")};
    return raw;
  }
  function templatesFor(name) {
    if (current.id === "workset") return catalog.filter(item => item.category === "subject" && item.type === "workset");
    if (name === "tube_template_code") return catalog.filter(item => item.category === "container" && item.type === "tube");
    if (name === "material_template_code" || current.id === "materials") return catalog.filter(item => item.category === "material");
    if (current.id === "qc-results") return catalog.filter(item => item.category === "data" && item.type === "qc");
    if (current.id === "runs") return catalog.filter(item => item.category === "data" && item.type === "sequencing-run");
    return catalog.filter(item => item.category !== "material" && !["well","rack-slot","operation","qc","sequencing-run","workset"].includes(item.type));
  }
  function templateInfo(value) {
    const panel = document.getElementById("action-template"), item = catalog.find(item => coordinates(item) === value);
    panel.replaceChildren(); if (!item) { panel.append(text("p", "Choose a persisted template.")); return; }
    panel.append(text("h3", item.name), objectLink(item.euid), text("p", coordinates(item)));
    const detail = document.createElement("details"); detail.append(text("summary", "Template properties and schema"), text("pre", JSON.stringify({properties:item.json_addl?.properties, schema:item.json_addl_schema}, null, 2), "labware-json")); panel.append(detail);
  }
  function objectEditor(raw, initial = {}) {
    const spec = schema(raw), element = document.createElement("div"), entries = new Map();
    for (const [name, item] of Object.entries(spec.properties || {})) {
      const control = fieldEditor(item, name, (spec.required || []).includes(name), initial?.[name]); entries.set(name, control); element.append(control.element);
    }
    let extras = null;
    if (spec.additionalProperties === true) {
      extras = document.createElement("textarea"); extras.rows = 4; extras.placeholder = '{}';
      const original = Object.fromEntries(Object.entries(initial || {}).filter(([name]) => !entries.has(name)));
      extras.value = Object.keys(original).length ? JSON.stringify(original, null, 2) : "";
      const label = text("label", "Additional fields (JSON object)"); label.append(extras); element.append(label);
    }
    return {element, entries, get() {
      const output = {};
      for (const [name, control] of entries) { const value = control.get(); if (value !== undefined) output[name] = value; }
      if (extras?.value.trim()) {
        const extra = JSON.parse(extras.value); if (!extra || typeof extra !== "object" || Array.isArray(extra)) throw new Error("Additional fields must be a JSON object");
        if (Object.keys(extra).some(name => entries.has(name))) throw new Error("Additional fields cannot replace named form fields");
        Object.assign(output, extra);
      }
      return output;
    }};
  }
  function fieldEditor(raw, name, required, initial) {
    const spec = schema(raw), wrapper = text("div", "", "labware-field"), title = (spec.title || name.replaceAll("_", " ")) + (required ? " *" : "");
    const id = "lab-field-" + (++serial), label = text("label", title); label.htmlFor = id; wrapper.append(label);
    const help = spec.description || hints[name]; if (help) wrapper.append(text("p", help, "labware-help"));
    const body = document.createElement("fieldset"); body.style.border = "0"; body.style.padding = "0"; wrapper.append(body);
    let nullInput, input, getValue, setValue, setChoices;
    const value = initial === undefined ? spec.default : initial;
    if (spec.nullable) {
      const nullLabel = text("label", "", "labware-checkbox"); nullInput = document.createElement("input"); nullInput.type = "checkbox";
      nullInput.checked = value === null || value === undefined; nullLabel.append(nullInput, document.createTextNode("Use null (no value)")); wrapper.insertBefore(nullLabel, body);
      const update = () => { body.disabled = nullInput.checked; }; nullInput.addEventListener("change", update); update();
    }
    if (spec.type === "object" && spec.properties) {
      const child = objectEditor(spec, value || {}); body.append(child.element);
      getValue = () => child.get(); setValue = val => { for (const [key, control] of child.entries) control.set(val?.[key]); };
    } else if (spec.type === "object") {
      input = document.createElement("textarea"); input.rows = 5; input.placeholder = '{}'; input.value = value === undefined || value === null ? "" : JSON.stringify(value, null, 2);
      getValue = () => {
        if (!input.value.trim()) { if (required) throw new Error(title + " requires a JSON object"); return undefined; }
        const val = JSON.parse(input.value); if (!val || typeof val !== "object" || Array.isArray(val)) throw new Error(title + " must be a JSON object"); return val;
      };
      setValue = val => { input.value = val === undefined ? "" : JSON.stringify(val, null, 2); };
    } else if (spec.type === "array" && schema(spec.items).type === "object") {
      const rows = [], list = document.createElement("div"), add = text("button", "Add " + name.replaceAll("_", " "), "btn btn-outline"); add.type = "button"; body.append(list, add);
      const addRow = val => {
        const row = objectEditor(spec.items, val), box = text("div", "", "labware-array-row"), remove = text("button", "Remove", "btn btn-outline"); remove.type = "button"; box.append(row.element, remove); list.append(box); rows.push({row,box});
        remove.onclick = () => { rows.splice(rows.findIndex(item => item.box === box), 1); box.remove(); updatePreview(); };
      };
      add.onclick = () => { addRow({}); updatePreview(); }; (value || []).forEach(addRow);
      getValue = () => { if (rows.length < (spec.minItems || 0)) throw new Error(title + " requires at least " + spec.minItems + " item(s)"); return rows.length || required ? rows.map(item => item.row.get()) : undefined; };
      setValue = val => { list.replaceChildren(); rows.length = 0; (val || []).forEach(addRow); };
    } else if (spec.type === "array") {
      input = document.createElement("textarea"); input.rows = 4; input.placeholder = "One value per line"; input.value = (value || []).join("\n");
      getValue = () => { const items = input.value.split(/\r?\n/).map(item => item.trim()).filter(Boolean); if (items.length < (spec.minItems || 0)) throw new Error(title + " requires at least " + spec.minItems + " item(s)"); return items.length || required ? items : undefined; };
      setValue = val => { input.value = (val || []).join("\n"); };
    } else if (spec.type === "boolean") {
      input = document.createElement("input"); input.type = "checkbox"; input.checked = value === true; getValue = () => input.checked; setValue = val => { input.checked = val === true; };
    } else {
      const options = spec.enum || (name.endsWith("template_code") ? templatesFor(name).map(coordinates) : null);
      if (options || ["lab","printer_euid","label_zpl_style"].includes(name) && current.printing) {
        input = document.createElement("select");
        setChoices = values => { const old = input.value; input.replaceChildren(new Option("Choose " + name.replaceAll("_", " "), "")); values.forEach(item => input.add(new Option(typeof item === "string" ? item : item.label, typeof item === "string" ? item : item.value))); input.value = old; };
        setChoices(options || []);
        if (name.endsWith("template_code")) input.addEventListener("change", () => templateInfo(input.value));
      } else { input = document.createElement("input"); input.type = ["integer","number"].includes(spec.type) ? "number" : "text"; if (input.type === "number") input.step = spec.type === "integer" ? "1" : "any"; }
      if (value !== undefined && value !== null) input.value = String(value);
      if (spec.minimum !== undefined) input.min = spec.minimum;
      if (spec.maximum !== undefined) input.max = spec.maximum;
      if (spec.minLength !== undefined) input.minLength = spec.minLength;
      if (spec.maxLength !== undefined) input.maxLength = spec.maxLength;
      getValue = () => {
        if (input.value === "") { if (required) throw new Error(title + " is required"); return undefined; }
        return ["integer","number"].includes(spec.type) ? Number(input.value) : input.value;
      };
      setValue = val => { input.value = val === undefined || val === null ? "" : String(val); };
    }
    if (input) { input.id = id; input.required = required; body.append(input); }
    return {element:wrapper, input, setChoices, get() { return nullInput?.checked ? null : getValue(); }, set(val) { if (nullInput) { nullInput.checked = val === null || val === undefined; body.disabled = nullInput.checked; } setValue(val); }};
  }
  function payload() { if (!editor) throw new Error("Choose an available API operation"); return editor.get(); }
  function updatePreview() {
    try { preview.textContent = JSON.stringify(payload(), null, 2); document.getElementById("action-schema-status").textContent = "Fields come from the published request schema. Required fields are marked *."; }
    catch (error) { preview.textContent = error.message; }
  }
  function initialValues(spec) {
    const params = new URLSearchParams(location.search), values = {};
    if (!spec.printing) { values.operation_key = "browser:" + crypto.randomUUID(); values.operation = spec.title; }
    if (!params.get("euid")) return values;
    const euid = params.get("euid");
    const key = {materials:"holder_euid", placements:"tube_euid", "qc-results":"well_euid", "index-associations":"library_well_euid", "workset-members":"target_workset_euid", "external-references":"source_euid", "identifier-references":"source_euid", properties:"euid", print:"euid"}[spec.id];
    if (key) values[key] = euid;
    if (spec.id === "runs") {
      values.pool_material_euid = euid;
      if (params.has("platform")) values.platform = params.get("platform");
      if (params.get("work_scope") === "pilot-exercise") {
        values.work_scope = "pilot-exercise"; values.pilot_workset_euid = params.get("pilot_workset_euid");
        values.workset_euid = values.pilot_workset_euid;
      }
    }
    if (spec.id === "transfers") values.source_holder_euids = [euid];
    if (spec.id === "properties" && params.has("revision")) values.expected_revision = Number(params.get("revision"));
    return values;
  }
  function helper(label, callback) {
    const button = text("button", label, "btn btn-outline"); button.type = "button";
    button.onclick = async () => { button.disabled = true; try { await callback(); updatePreview(); } catch (error) { showError(result,error); } finally { button.disabled = false; } }; fields.append(button);
  }
  function nextLoads(data) {
    const heading = text("h3", "When the carrier is physically loaded");
    result.append(heading);
    const previous = new URLSearchParams(location.search);
    for (const load of data.loads) {
      const qs = new URLSearchParams({load_run:data.run.euid, load_carrier:load.carrier_euid, load_pool:load.pool_euid});
      if (previous.get("euid") === load.pool_euid && previous.get("source_tube"))
        qs.set("load_tube", previous.get("source_tube"));
      if (previous.get("work_scope") === "pilot-exercise") {
        qs.set("work_scope", "pilot-exercise"); qs.set("pilot_workset_euid", previous.get("pilot_workset_euid"));
      }
      const a = text("a", "Record load onto " + load.carrier_euid, "btn btn-outline");
      a.href = "/bench?" + qs; result.append(a);
    }
  }
  async function printingChoices(activeEditor) {
    const provider = await request(config.printing_api_base + "/status");
    if (activeEditor !== editor) return;
    document.getElementById("action-description").textContent = provider.message;
    if (!provider.dispatch_enabled) return;
    const responses = await Promise.allSettled([request(config.printing_api_base + "/labs"), request(config.printing_api_base + "/label-profiles")]);
    if (activeEditor !== editor) return;
    const failures = [];
    responses.forEach((response, index) => {
      if (response.status === "rejected") { failures.push(response.reason.message); return; }
      if (index === 0) activeEditor.entries.get("lab").setChoices(response.value.labs);
      else activeEditor.entries.get("label_zpl_style").setChoices(response.value.label_profiles.map(profile => profile.profile_name));
    });
    if (failures.length) throw new Error(failures.join("\n"));
    activeEditor.entries.get("lab").input.addEventListener("change", async event => {
      const printer = activeEditor.entries.get("printer_euid"); printer.setChoices([]);
      if (!event.target.value) return;
      try { const data = await request(config.printing_api_base + "/printers?" + new URLSearchParams({lab:event.target.value})); if (editor === activeEditor && activeEditor.entries.get("lab").get() === data.lab) printer.setChoices(data.printers.map(item => ({value:item.printer_euid,label:item.printer_name + " · " + item.printer_euid}))); }
      catch (error) { showError(result,error); }
    });
  }
  async function choose() {
    current = specs.find(item => item.id === select.value); if (!current) return;
    const endpoint = (current.printing ? config.printing_api_base : config.lab_actions_api_base) + "/" + current.path;
    const operation = openapi.paths[endpoint]?.post;
    if (!operation?.requestBody?.content?.["application/json"]?.schema) throw new Error("Published JSON request schema is missing for POST " + endpoint);
    document.getElementById("action-title").textContent = current.title;
    document.getElementById("action-description").textContent = current.description;
    document.getElementById("action-endpoint").textContent = "POST " + endpoint;
    document.getElementById("action-access").textContent = config.can_write ? "" : "Your current role can read these fields but cannot submit business changes or print jobs.";
    result.replaceChildren(); editor = objectEditor(operation.requestBody.content["application/json"].schema, initialValues(current)); fields.replaceChildren(editor.element);
    submit.disabled = !config.can_write; fresh.disabled = false; submit.textContent = current.printing ? "Accept label request" : "Submit operation";
    const params = new URLSearchParams(location.search); params.set("action", current.id); history.replaceState({}, "", location.pathname + "?" + params);
    if (current.id === "properties") helper("Load the current object and revision", async () => {
      const object = await request(config.labware_api_base + "/objects/" + encodeURIComponent(editor.entries.get("euid").get()));
      editor.entries.get("expected_revision").set(object.record_revision); showResult(result,object,"Loaded for this edit. Enter the intended changes and a correction reason.");
    });
    if (["placements", "storage-placements"].includes(current.id)) helper("Read the current physical placement", async () => {
      const euid = editor.entries.get(current.id === "placements" ? "tube_euid" : "container_euid").get();
      const projection = await request(config.labware_api_base + "/graph?" + new URLSearchParams({start_euid:euid,depth:"1",max_nodes:"2000"}));
      const matches = projection.elements.edges.map(item => item.data).filter(edge => ["rack_placement", "storage_placement"].includes(edge.relationship_type) && edge.child_euid === euid && edge.state === "active");
      if (matches.length > 1) throw new Error("The recorded tube has more than one active placement");
      editor.entries.get("expected_current_placement_euid").set(matches.length ? matches[0].euid : null);
      showResult(result,{tube_euid:euid,active_placement:matches.length ? matches[0] : null},"Current placement precondition loaded.");
    });
    const selectedTemplate = [...editor.entries].find(([name]) => name.endsWith("template_code"));
    if (selectedTemplate) templateInfo(selectedTemplate[1].input?.value); else document.getElementById("action-template").replaceChildren(text("p","This operation uses existing records; its endpoint controls the native relationship types."));
    updatePreview();
    if (current.printing) await printingChoices(editor);
  }
  select.addEventListener("change", () => choose().catch(error => showError(result,error)));
  fresh.addEventListener("click", () => choose().catch(error => showError(result,error)));
  form.addEventListener("input", updatePreview); form.addEventListener("change", updatePreview);
  form.addEventListener("submit", async event => {
    event.preventDefault(); if (busy || !config.can_write) return;
    const endpoint = (current.printing ? config.printing_api_base : config.lab_actions_api_base) + "/" + current.path;
    let body;
    try { body = payload(); } catch (error) { showError(result,error); return; }
    busy = true; submit.disabled = true; select.disabled = true; fresh.disabled = true;
    try {
      result.replaceChildren(text("p", "Submitting the displayed request…"));
      const response = await request(endpoint,{method:"POST",body});
      showResult(result,response,current.printing ? response.message : "The native operation returned this result.");
      if (current.id === "runs") nextLoads(response);
      const submitted = document.createElement("details"); submitted.append(text("summary", "Submitted request"), text("pre", JSON.stringify(body, null, 2), "labware-json")); result.append(submitted);
      fresh.disabled = false;
    } catch (error) {
      showError(result,error);
      if (current.printing) result.append(text("p","Bloom did not return a successful acceptance response. No automatic retry was made."));
      else submit.disabled = false;
      fresh.disabled = false;
    } finally { busy = false; select.disabled = false; }
  });
  async function start() {
    const loaded = await Promise.allSettled([request(config.openapi_path),request(config.labware_api_base + "/catalog")]);
    const failures = loaded.filter(item => item.status === "rejected");
    if (failures.length) throw new Error(failures.map(item => item.reason.message).join("\n"));
    openapi = loaded[0].value; catalog = loaded[1].value.templates;
    window.BloomBulk(catalog);
    select.replaceChildren(...specs.map(item => new Option(item.title,item.id))); select.disabled = false;
    const chosen = new URLSearchParams(location.search).get("action");
    if (chosen && !specs.some(item => item.id === chosen)) throw new Error("Unknown lab action: " + chosen);
    select.value = chosen || specs[0].id; await choose();
  }
  start().catch(error => showError(result,error));
})();
