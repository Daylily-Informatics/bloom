/* Operator-owned stock maps, individual physical copies and actual well assignments. */
(() => {
  "use strict";
  const {config, request, text, objectLink, actionLink, showError} = window.BloomAPI;
  const read = config.labware_api_base;
  const write = config.lab_actions_api_base;
  const byId = id => document.getElementById(id);
  const post = (url, body) => request(url, {method: "POST", body});
  const form = byId("stock-map-form");
  const copies = byId("stock-copies");
  const owner = document.querySelector("[data-operator]").dataset;
  const storagePrefix = "bloom.index-stock:" + JSON.stringify([owner.tenant, owner.operator]) + ":";
  const pageQuery = new URLSearchParams(location.search);
  function poolScope() {
    const plan = window.BloomBenchPlan, ctx = plan?.get();
    if (plan?.id && !ctx) throw new Error("Wait for the assigned Plan work to load.");
    const chosen = pageQuery.get("work_scope"), workset = pageQuery.get("pilot_workset_euid");
    if (chosen && ctx?.work_scope && (chosen !== ctx.work_scope || (workset || null) !== (ctx.pilot_workset_euid || null)))
      throw new Error("The selected queue differs from the Plan's workset.");
    const scope = ctx?.work_scope || chosen || "ordinary";
    const euid = ctx?.pilot_workset_euid || workset;
    if (scope === "ordinary" && !euid) return {};
    if (scope !== "pilot-exercise" || !euid) throw new Error("Select a specific TESTING workset to open its pooling queue.");
    return {work_scope: scope, pilot_workset_euid: euid};
  }
  function poolActionScope() {
    const scope = poolScope();
    return scope.pilot_workset_euid ? {...scope, workset_euid: scope.pilot_workset_euid} : {};
  }
  const profiles = {
    ILMN: {"ilmn-dual": ["Dual index", "well, i7_id, i7_sequence, i5_id, i5_sequence"],
      "ilmn-single-i7": ["Single i7", "well, i7_id, i7_sequence"]},
    ONT: {"ont-barcode": ["ONT barcode", "well, barcode_id, barcode_sequence"]},
    ULTIMA: {"ultima-primary": ["Ultima primary barcode", "well, Index_Barcode_Num, Index_Barcode_Sequence"]}
  };

  function button(label, click) {
    const node = text("button", label, "btn btn-outline btn-sm");
    node.type = "button";
    node.addEventListener("click", click);
    return node;
  }
  function field(label, element) {
    const wrapper = text("label", label);
    wrapper.append(element);
    return wrapper;
  }
  function input(hint) {
    const node = document.createElement("input");
    node.placeholder = hint; node.autocomplete = "off";
    return node;
  }
  function table(headers, rows) {
    const container = text("div", "", "bench-scroll");
    const node = text("table", "", "bench-table");
    const head = node.createTHead().insertRow();
    for (const label of headers) {
      const th = text("th", label); th.scope = "col"; head.append(th);
    }
    const body = node.createTBody();
    for (const values of rows) {
      const row = body.insertRow();
      for (const value of values) {
        const cell = row.insertCell();
        if (value instanceof Node) cell.append(value);
        else cell.textContent = value ?? "";
      }
    }
    container.append(node);
    return container;
  }
  function indexLabel(index) {
    return Object.entries(index || {}).filter(([key]) => key !== "profile")
      .map(([key, value]) => key + " " + value).join(" · ");
  }
  function receipt(target, result) {
    if (result.operation_receipt_euid)
      target.append(objectLink(result.operation_receipt_euid, "View operation receipt"));
  }
  function selectOptions(select, list) {
    select.replaceChildren();
    for (const [value, label] of list) select.add(new Option(label, value));
  }
  // Reuse the native operation identity after an ambiguous response, including a tab reload.
  async function command(path, operation, body) {
    const contents = new TextEncoder().encode(JSON.stringify([path, operation, body]));
    const hash = await crypto.subtle.digest("SHA-256", contents);
    const digest = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, "0")).join("");
    const slot = storagePrefix + "operation:" + digest;
    const key = sessionStorage.getItem(slot) || "bench-library:" + crypto.randomUUID();
    sessionStorage.setItem(slot, key);
    const result = await post(write + path, {...body, operation, operation_key: key});
    sessionStorage.removeItem(slot);
    return result;
  }
  function guard(formNode, target, action) {
    return async event => {
      event.preventDefault();
      if (formNode.getAttribute("aria-busy") === "true") return;
      formNode.setAttribute("aria-busy", "true");
      const wasDisabled = [...formNode.querySelectorAll("button, input, select, textarea")]
        .map(element => [element, element.disabled]);
      for (const [element] of wasDisabled) element.disabled = true;
      try { await action(event); }
      catch (error) { showError(target, error); }
      finally {
        formNode.removeAttribute("aria-busy");
        for (const [element, disabled] of wasDisabled) element.disabled = disabled;
      }
    };
  }
  function canonicalWell(value) {
    const match = /^([a-z])(\d+)$/i.exec(value.trim());
    if (!match || +match[2] < 1) throw new Error("Enter a letter and a positive column number for well " + value + ".");
    return match[1].toUpperCase() + match[2].replace(/^0+(?=\d)/, "").padStart(2, "0");
  }
  async function physicalWells(plate, addresses) {
    if (!plate) throw new Error("Scan the physical library plate EUID.");
    const unique = [...new Set(addresses.map(canonicalWell))];
    const found = new Map();
    // Fixed positions use the published plate geometry and server-issued well identities.
    for (let i = 0; i < unique.length; i += 8) {
      await Promise.all(unique.slice(i, i + 8).map(async address => {
        const query = new URLSearchParams({row: address[0], column: address.slice(1)});
        const result = await request(read + "/positions/" + encodeURIComponent(plate) + "?" + query);
        found.set(address, result.object.euid);
      }));
    }
    return found;
  }
  function stockScanner({platform = null, selectWell = false} = {}) {
    const panel = text("div", "", "library-scan");
    const method = document.createElement("select");
    selectOptions(method, [["euid", "Bloom plate EUID"], ["barcode", "Supplier barcode"]]);
    const id = input("Scan the stock plate"), issuer = input("Issuer of the printed barcode");
    const issuerLabel = field("Barcode issued by", issuer); issuerLabel.hidden = true;
    const sourceWell = document.createElement("select");
    const selection = field("Stock well actually used", sourceWell);
    selection.hidden = true;
    const status = text("div", "", "library-stock-preview");
    status.setAttribute("aria-live", "polite");
    let plate = null, version = 0;
    function invalidate() {
      ++version; plate = null; sourceWell.replaceChildren(); selection.hidden = true; status.replaceChildren();
      issuerLabel.hidden = method.value !== "barcode";
    }
    function selector() {
      if (!id.value.trim()) throw new Error("Scan the physical index stock plate.");
      if (method.value === "euid") return {euid: id.value.trim()};
      if (!issuer.value.trim()) throw new Error("Enter the issuer of this printed plate barcode.");
      return {namespace: issuer.value.trim(), barcode: id.value.trim()};
    }
    async function resolve() {
      const generation = ++version;
      plate = null; selection.hidden = true; status.textContent = "Looking up stock plate…";
      try {
        const value = await post(read + "/index-stock/resolve", {plate: selector()});
        if (generation !== version) return;
        if (platform && value.platform !== platform) throw new Error("This is a " + value.platform + " stock plate. This library requires " + platform + ".");
        plate = value;
        status.replaceChildren(objectLink(plate.plate_euid, plate.name + " · " + plate.plate_euid),
          document.createTextNode(" · " + plate.profile + " · "), objectLink(plate.map_euid, "Stock map"));
        if (selectWell) {
          selectOptions(sourceWell, [["", "Choose the stock well"], ...plate.wells.map(row => [row.well, row.well + " · " + indexLabel(row.sequencing_index)])]);
          selection.hidden = false;
        } else {
          const details = document.createElement("details");
          details.append(text("summary", "Inspect " + plate.wells.length + " stock wells"),
            table(["Stock well", "Index"], plate.wells.map(row => [objectLink(row.well_euid, row.well), indexLabel(row.sequencing_index)])));
          status.append(details);
        }
      } catch (error) { if (generation === version) showError(status, error); }
    }
    method.addEventListener("change", invalidate);
    id.addEventListener("input", invalidate); issuer.addEventListener("input", invalidate);
    for (const node of [id, issuer]) node.addEventListener("keydown", event => {
      if (event.key === "Enter") { event.preventDefault(); resolve(); }
    });
    panel.append(field("Scan index stock by", method), field("Stock plate", id), issuerLabel,
      button("Look up stock plate", resolve), status, selection);
    function selected() {
      if (!plate) throw new Error("Look up the scanned index stock plate first.");
      return plate;
    }
    return {element: panel, selected, use() {
      selected();
      if (!sourceWell.value) throw new Error("Choose the stock well used for this library.");
      return {stock_plate: selector(), stock_well: sourceWell.value};
    }};
  }
  function changeProfile() {
    const platform = form.elements.platform.value;
    selectOptions(form.elements.profile, Object.entries(profiles[platform]).map(([id, [name]]) => [id, name]));
    showHeaders();
  }
  function showHeaders() {
    const e = form.elements;
    byId("map-headers").textContent = "File columns: " + profiles[e.platform.value][e.profile.value][1];
  }
  form.elements.platform.addEventListener("change", changeProfile);
  form.elements.profile.addEventListener("change", showHeaders);
  changeProfile();
  const mapResult = byId("stock-map-result");
  form.addEventListener("submit", guard(form, mapResult, async event => {
    const e = form.elements, file = e.file.files[0];
    const ext = file.name.split(".").pop().toLowerCase();
    if (!["csv", "tsv"].includes(ext)) throw new Error("Select a .csv or .tsv map.");
    const registering = event.submitter?.value === "register";
    const ctx = registering ? await window.BloomBenchPlan.assertStage("stock") : null;
    if (ctx && ctx.platform !== e.platform.value) throw new Error("Choose the platform requested by this Plan.");
    const data = await post((registering ? write + "/index-stock/maps" : read + "/index-stock/preview"), {
      platform: e.platform.value, profile: e.profile.value, namespace: e.namespace.value.trim(), catalog_name: e.catalog.value.trim(),
      revision: e.revision.value.trim(), filename: file.name, format: ext, content: await file.text()});
    mapResult.replaceChildren(text("p", data.rows.length + " mapped wells · " + data.catalog_name + " " + data.revision));
    if (registering) {
      mapResult.append(objectLink(data.map_euid, "Registered map " + data.map_euid));
      if (copies) copies.elements.map.value = data.map_euid;
      if (ctx) await window.BloomBenchPlan.attachReceipt("stock",
        {stock_map_euid: data.map_euid, stock_map_operation_key: data.operation_id}, mapResult);
    } else {
      mapResult.append(table(["Well", "Index"], data.rows.map(row => [row.well, indexLabel(row.sequencing_index)])));
    }
  }));
  if (copies) {
    const target = byId("stock-copies-result");
    copies.addEventListener("submit", guard(copies, target, async () => {
      const e = copies.elements, count = e.count.valueAsNumber;
      const ctx = await window.BloomBenchPlan.assertStage("stock");
      if (ctx?.selection?.stock_map_euid && ctx.selection.stock_map_euid !== e.map.value.trim())
        throw new Error("Choose the stock map registered for this Plan activity.");
      const codes = e.barcodes.value.trim() ? e.barcodes.value.trim().split(/\r?\n/).map(x => x.trim()) : [];
      const issuer = e.issuer.value.trim(), prefix = e.prefix.value.trim();
      if ((issuer || codes.length) && (!issuer || codes.length !== count || codes.some(c => !c) || new Set(codes).size !== count))
        throw new Error("Supply one issuer and one distinct printed barcode per copy, or leave both blank.");
      const specs = Array.from({length: count}, (_, i) => ({name: count === 1 ? prefix : prefix + " " + (i + 1),
        ...(codes.length ? {barcode: {namespace: issuer, value: codes[i]}} : {})}));
      const data = await command("/index-stock/copies", "Prepare physical index stock plates", {map_euid: e.map.value.trim(), copies: specs});
      target.replaceChildren(table(["Physical stock plate", "Barcode", "Mapped wells", "Label"], data.plates.map(p =>
        [objectLink(p.plate_euid, p.name + " · " + p.plate_euid), p.barcode?.value || p.plate_euid,
          p.wells.length, actionLink("print", p.plate_euid, "Label request")])));
      receipt(target, data); e.prefix.value = ""; e.barcodes.value = "";
      if (ctx) await window.BloomBenchPlan.attachReceipt("stock",
        {stock_map_euid: data.map_euid, stock_copy_operation_key: data.operation_id}, target);
    }));
  }
  const assigning = byId("stock-index-form"), inspect = stockScanner();
  byId("stock-inspect").append(inspect.element);
  const assigned = byId("stock-index-result");
  const useMap = byId("plan-use-map"), useStock = byId("plan-use-stock");
  if (useMap) useMap.addEventListener("click", guard(copies, mapResult, async () => {
    const ctx = await window.BloomBenchPlan.assertStage("stock");
    const id = copies.elements.map.value.trim();
    if (!ctx || !id) throw new Error("Enter the EUID of the map for the stock Plan.");
    const map = await request(read + "/index-stock/maps/" + encodeURIComponent(id));
    if (map.platform !== ctx.platform) throw new Error("This map belongs to a different platform.");
    await window.BloomBenchPlan.attach("stock", {stock_map_euid: map.map_euid});
    mapResult.replaceChildren(objectLink(map.map_euid, "Selected map " + map.map_euid));
  }));
  if (useStock) useStock.addEventListener("click", guard(assigning, assigned, async () => {
    const ctx = await window.BloomBenchPlan.assertStage("index"), stock = inspect.selected();
    if (!ctx || stock.platform !== ctx.platform) throw new Error("Choose a stock plate for the Plan platform.");
    await window.BloomBenchPlan.attach("index", {stock_plate: {euid: stock.plate_euid}});
    assigned.replaceChildren(objectLink(stock.plate_euid, "Selected physical stock plate " + stock.plate_euid));
  }));
  assigning.addEventListener("submit", guard(assigning, assigned, async () => {
    if (!config.can_write) return;
    const plate = inspect.selected(), e = assigning.elements;
    const ctx = await window.BloomBenchPlan.assertStage("index");
    if (ctx && ctx.platform !== plate.platform) throw new Error("The scanned stock plate belongs to another platform.");
    const pairs = e.pairs.value.trim().split(/\r?\n/).map((line, i) => {
      const values = line.trim().split(/[\s,;]+/);
      if (values.length !== 2) throw new Error("Enter one source and one destination well on line " + (i + 1) + ".");
      return values.map(canonicalWell);
    });
    const wells = await physicalWells(e.library_plate.value.trim(), pairs.map(pair => pair[1]));
    const data = await command("/index-stock/assignments", "Apply scanned stock indexes to libraries",
      {stock_plate: {euid: plate.plate_euid}, assignments: pairs.map(([source, dest]) => ({source_well: source, library_well_euid: wells.get(dest)}))});
    assigned.replaceChildren(table(["Library", "Library well", "Actual stock well", "Applied index relationship"], data.assignments.map(row =>
      [objectLink(row.library_euid), objectLink(row.library_well_euid), objectLink(row.stock_well_euid), objectLink(row.index_edge_euid)])));
    receipt(assigned, data); e.pairs.value = "";
    if (ctx) await window.BloomBenchPlan.attachReceipt("index", {stock_plate: {euid: plate.plate_euid},
      stock_assignment_operation_key: data.operation_id}, assigned);
  }));
  document.addEventListener("bloom-plan-work-ready", event => {
    const ctx = event.detail;
    if (ctx.stage === "stock") {
      form.elements.platform.value = ctx.platform; changeProfile();
      if (copies && ctx.selection?.stock_map_euid) copies.elements.map.value = ctx.selection.stock_map_euid;
      if (useMap) useMap.hidden = false;
    }
    if (ctx.stage === "index" && useStock) useStock.hidden = false;
  });
  window.BloomLibraryBench = {stockScanner, table, indexLabel, read, write, byId, post, guard, command, receipt,
    physicalWells, canonicalWell, storagePrefix, button, poolScope, poolActionScope};
})();
