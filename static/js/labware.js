/* Shared Bloom labware/v2 presentation. Native objects/lineage come only from
 * the owner projection. view:* IDs decorate the canvas; they are not EUIDs.
 */
(() => {
  "use strict";
  const clone = value => JSON.parse(JSON.stringify(value));
  const key = target => target.service_id + "\u0000" + target.euid;
  const xml = value => String(value).replace(/[<>&"']/g, c => ({"<":"&lt;",">":"&gt;","&":"&amp;",'"':"&quot;","'":"&apos;"}[c]));
  const point = () => ({x: 0, y: 0});
  const size = value => value * 1.5;
  const svgImage = svg => "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
  const symbolImage = body => svgImage('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 72 96">' + body + '</svg>');
  const symbols = {
    tube: symbolImage('<path d="M18 19H54V72Q54 80 36 92Q18 80 18 72Z" fill="#386581" stroke="#d2efff" stroke-width="3"/><rect x="12" y="5" width="48" height="17" rx="4" fill="#66d2df" stroke="#d2efff" stroke-width="3"/><path d="M22 9V18M29 9V18M36 9V18M43 9V18M50 9V18" stroke="#246678" stroke-width="2"/><rect x="25" y="29" width="22" height="19" rx="2" fill="#dcebf2"/><path d="M45 56H52M45 65H52M45 74H50" stroke="#b4d9ed" stroke-width="2"/>'),
    kit: symbolImage('<path d="M25 24V13Q25 8 30 8H42Q47 8 47 13V24" fill="none" stroke="#a6f3d2" stroke-width="5"/><path d="M10 23H62L69 34V77L61 87H11L3 77V34Z" fill="#235d55" stroke="#a6f3d2" stroke-width="3"/><path d="M4 42H68" stroke="#a6f3d2" stroke-width="3"/><rect x="29" y="36" width="14" height="12" rx="3" fill="#d5ffeb"/><path d="M18 61H54M18 70H43" stroke="#77cbb0" stroke-width="3"/>'),
    package: symbolImage('<path d="M4 24L36 9L68 24V72L36 88L4 72Z" fill="#775031" stroke="#f2c99b" stroke-width="3"/><path d="M4 24L36 40L68 24M36 40V88M20 17L52 33V48" fill="none" stroke="#f2c99b" stroke-width="3"/><path d="M13 46L27 53V65L13 58Z" fill="#fff0d5"/>'),
    paperwork: symbolImage('<path d="M12 5H45L63 23V90H12Z" fill="#f6e9c9" stroke="#cfad77" stroke-width="3"/><path d="M45 5V24H63" fill="#c7a874" stroke="#cfad77" stroke-width="3"/><path d="M22 38H53M22 49H53M22 60H53M22 71H44" stroke="#756751" stroke-width="3"/>'),
    scan: symbolImage('<path d="M3 28V6H22M50 6H69V28M3 68V90H22M50 90H69V68" fill="none" stroke="#b5a0ff" stroke-width="4"/><path d="M24 25H48V68L36 80L24 68Z" fill="#35435f" stroke="#d9d0ff" stroke-width="3"/><rect x="21" y="16" width="30" height="10" rx="2" fill="#b5a0ff"/><path d="M7 48H65" stroke="#70ffdf" stroke-width="4"/><path d="M30 33V41M36 33V41M42 33V41" stroke="#d9d0ff" stroke-width="2"/>'),
    order: symbolImage('<rect x="11" y="12" width="50" height="78" rx="5" fill="#384c68" stroke="#a9c8f4" stroke-width="3"/><rect x="25" y="5" width="22" height="15" rx="4" fill="#a9c8f4"/><path d="M21 35L25 39L32 31M37 35H52M21 53L25 57L32 49M37 53H52M21 71H52" fill="none" stroke="#e5f1ff" stroke-width="3"/>'),
    person: symbolImage('<circle cx="36" cy="25" r="16" fill="#36566e" stroke="#a6d7ed" stroke-width="3"/><path d="M9 86V70Q9 49 36 49Q63 49 63 70V86Z" fill="#36566e" stroke="#a6d7ed" stroke-width="3"/>'),
  };
  const panelColors = {
    plate: {fill: "#143b50", header: "#215c78", stroke: "#79d7ed", grid: "#408ca8", text: "#e5f9ff"},
    rack: {fill: "#382b18", header: "#65491f", stroke: "#e9bc67", grid: "#9c7742", text: "#fff0d2"},
    unassigned: {fill: "#35273f", header: "#65446d", stroke: "#d9a2ed", grid: "#9b78aa", text: "#f9e9ff"},
    other: {fill: "#17283d", header: "#30475f", stroke: "#a2bedb", grid: "#789bbb", text: "#e8f2ff"},
  };
  function symbolFor(data, scanIds) {
    if (data.category === "container" && data.type === "tube") return "tube";
    // A scan is identified by its persisted tube_scan relationship, never by
    // an artifact filename or a copied object identifier.
    if (scanIds.has(data.id)) return "scan";
    if (data.category === "logistics" && data.type === "order_test-kit") return "kit";
    if (data.category === "logistics" && data.type === "shipment") return "package";
    if (data.category === "accessioning" && ["paperwork", "document"].includes(data.type)) return "paperwork";
    if ((data.category === "ordering" && ["order", "order-test"].includes(data.type)) || (data.category === "accessioning" && data.type === "session")) return "order";
    if (data.category === "subjects" && data.type === "subject-ref") return "person";
    return null;
  }
  function definition(contentMode = "embedded") {
    return {contract: "tapdb.dag-view-definition/v2", layout: "labware",
      arrow_direction: "child_to_parent", content_mode: contentMode, time_order: "older_left",
      group_offsets: [], node_offsets: [], lanes: [],
      visibility: {historical_placements: true, empty_positions: true, hidden_nodes: [], hidden_edges: [], hidden_relationship_types: []},
      viewport: {mode: "fit"}, replay: {rate: 1.0, fit_on_step: true}, labels: ["euid", "name", "type", "position"]};
  }
  function gridImage(panel, owner, zoom) {
    const w = panel.width, h = panel.height, g = panel.geometry;
    const plate = owner.type === "plate";
    const colors = panelColors[plate ? "plate" : owner.type === "rack" ? (panel.unassigned ? "unassigned" : "rack") : "other"];
    const outline = plate
      ? '<path d="M18 2H' + (w-18) + 'L' + (w-2) + ' 18V' + (h-18) + 'L' + (w-18) + ' ' + (h-2) + 'H18L2 ' + (h-18) + 'V18Z"'
      : '<rect x="2" y="2" rx="18" width="' + (w-4) + '" height="' + (h-4) + '"';
    let svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + h + '">' + outline + ' fill="' + colors.fill + '" stroke="' + colors.stroke + '" stroke-width="3"/><rect x="14" y="12" width="' + (w-28) + '" height="43" rx="6" fill="' + colors.header + '"/><path d="M14 59H' + (w-14) + '" stroke="' + colors.stroke + '"/>';
    if (g) {
      g.column_labels.forEach((label, c) => { svg += '<text x="' + (80+c*80) + '" y="82" fill="' + colors.text + '" text-anchor="middle" font-size="' + DayhoffCytoscapeTypography.atZoom(size(13), zoom) + '">' + xml(label) + '</text>'; });
      g.row_labels.forEach((label, r) => {
        svg += '<text x="17" y="' + (127+r*80) + '" fill="' + colors.text + '" font-size="' + DayhoffCytoscapeTypography.atZoom(size(14), zoom) + '">' + xml(label) + '</text>';
        g.column_labels.forEach((_, c) => { svg += (plate
          ? '<circle cx="' + (80+c*80) + '" cy="' + (121+r*80) + '" r="36"'
          : '<rect x="' + (44+c*80) + '" y="' + (85+r*80) + '" width="72" height="72" rx="7"') + ' fill="none" stroke="' + colors.grid + '" stroke-width="2"/>'; });
      });
    } else svg += '<text x="20" y="' + (h-20) + '" fill="' + colors.text + '" font-size="' + DayhoffCytoscapeTypography.atZoom(size(13), zoom) + '">' + (panel.unassigned ? 'Unassigned · one permanent multi-occupant slot' : 'Geometry unavailable · no positions inferred') + '</text>';
    return svgImage(svg + "</svg>");
  }
  function timestamp(value) {
    if (value === null) return null;
    const match = value.match(/^(.*?)(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$/);
    if (!match) throw new Error("Invalid recorded relationship timestamp");
    const millis = Date.parse(match[1] + match[3]);
    if (!Number.isFinite(millis) || (match[2] || "").length > 9) throw new Error("Unsupported recorded timestamp precision");
    return BigInt(millis) * 1000000n + BigInt((match[2] || "").padEnd(9, "0"));
  }
  function render({container, playbackContainer, controlsBefore, detailContainer, payload: sourcePayload, ownerOrigin, manifestPath, savedDefinition, labwarePresentation, onPresentationChange, onLabwarePresentationChange}) {
    const payload = window.LabwarePresentation.prepare(sourcePayload, labwarePresentation);
    if (payload.contract !== "bloom.labware/v2") throw new Error("Bloom labware/v2 is required");
    if (!ownerOrigin || !detailContainer || !controlsBefore || !playbackContainer) throw new Error("Explicit owner, detail, replay and controls mounts are required");
    const frames = payload.frames;
    if (!frames.length) throw new Error("Owner projection did not supply a display frame");
    const urlMode = new URLSearchParams(location.search).get("labware_view");
    let view = savedDefinition ? clone(savedDefinition) : definition(urlMode === null ? "embedded" : urlMode);
    if (view.contract !== "tapdb.dag-view-definition/v2" || view.layout !== "labware") throw new Error("An explicit v2 labware view is required");
    if (!["embedded", "parallel"].includes(view.content_mode)) throw new Error("Unsupported content lane mode");
    const groupOffsets = new Map(view.group_offsets.map(item => [key(item.group), clone(item.delta)]));
    const nodeOffsets = new Map(view.node_offsets.map(item => [key(item.node), clone(item.delta)]));
    const playback = document.createElement("section");
    playback.className = "labware-replay";
    playback.innerHTML = '<div class="labware-replay-bar"><strong data-lw="clock-label">Recorded relationship history</strong><button data-lw="reset" type="button">Reset</button><button data-lw="prev" type="button">Previous</button><button data-lw="play" type="button">Play</button><button data-lw="next" type="button">Next</button><select data-lw="rate" aria-label="Replay rate"><option value="1">Realtime</option><option value="0.5">½×</option><option value="0.2">⅕×</option><option value="2">2×</option><option value="5">5×</option></select><button data-lw="zoom-in" type="button" aria-label="Zoom in">＋</button><button data-lw="zoom-out" type="button" aria-label="Zoom out">−</button><button data-lw="focus" type="button">Focus labware</button><button data-lw="fit" type="button">Fit all</button></div><input data-lw="slider" aria-label="Recorded operation step" type="range" min="0" step="1"><div data-lw="time" class="labware-replay-time"></div><div data-lw="history-message" class="labware-replay-message" role="status"></div><div data-lw="viewport-message" class="labware-replay-message"></div>';
    playbackContainer.replaceChildren(playback);
    const controls = document.createElement("section");
    controls.className = "labware-view-options";
    controls.style.cssText = "padding:12px;background:#111c2c;color:#f5f8ff;border:1px solid #8da7c2;border-radius:8px;margin:8px 0;font:calc(14px + var(--dayhoff-font-offset, 0px)) system-ui;";
    controls.innerHTML = '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><strong>View options</strong><button data-lw="download">Download graph JSON</button><label>View <select data-lw="mode"><option value="embedded">Contents in containers</option><option value="parallel">Parallel content / container lanes</option></select></label></div><div style="display:flex;flex-wrap:wrap;gap:12px;margin:8px 0"><label><input type="checkbox" data-lw="historical"> Historical placements</label><label><input type="checkbox" data-lw="empty"> Empty positions</label><label><input type="checkbox" data-lw="autofit"> Fit on each step</label><button data-lw="hide">Hide selected</button><button data-lw="restore">Show all</button><button data-lw="trace">Stop trace</button></div><details><summary>Lane and relationship visibility</summary><div data-lw="lanes"></div><div data-lw="relations"></div></details><div style="margin:8px 0"><span style="color:#64fff0">━ Active placement</span> · <span style="color:#c2cbd7">┄ Historical placement</span> · <span style="color:#ffd16a">⋯ History unavailable</span> · Arrows: child → parent</div><div>Drag a plate/rack header or border to move its active contents together. In parallel mode, drag material independently. Double-click a node to pulse its ancestors and descendants.</div><div data-lw="warnings" style="color:#ffd58c;white-space:pre-wrap;margin-top:8px"></div>';
    controlsBefore.parentElement.insertBefore(controls, controlsBefore);
    const legend = document.createElement("details"), legendTitle = document.createElement("summary"), legendItems = document.createElement("div");
    legendTitle.textContent = "Object shapes and colors";
    legendItems.style.cssText = "display:flex;flex-wrap:wrap;gap:12px 20px;align-items:center;padding:10px 0";
    [["kit", "Kit"], ["package", "Package"], ["tube", "Tube"], ["paperwork", "Paperwork"], ["scan", "Tube scan"], ["order", "Order / accession session"], ["person", "Subject reference"]].forEach(([symbol, label]) => {
      const item = document.createElement("span"), icon = document.createElement("img");
      item.style.cssText = "display:inline-flex;align-items:center;gap:7px";
      icon.src = symbols[symbol]; icon.alt = ""; icon.width = 24; icon.height = 32;
      item.append(icon, document.createTextNode(label)); legendItems.append(item);
    });
    [["plate", "Plate · round wells"], ["rack", "Assigned rack · fixed slots"], ["unassigned", "Unassigned rack · shared slot"]].forEach(([kind, label]) => {
      const item = document.createElement("span"), swatch = document.createElement("span"), colors = panelColors[kind];
      item.style.cssText = "display:inline-flex;align-items:center;gap:7px";
      swatch.style.cssText = "display:inline-block;width:30px;height:22px;border:2px solid " + colors.stroke + ";background:" + colors.fill + ";border-radius:" + (kind === "plate" ? "2px" : "7px");
      item.append(swatch, document.createTextNode(label)); legendItems.append(item);
    });
    const legendNote = document.createElement("div");
    legendNote.textContent = "Shapes and base colors identify recorded object types. QC borders and placement line styles show state separately. Material dots are actual portions, not fill-level measurements.";
    legend.append(legendTitle, legendItems, legendNote); controls.append(legend);
    const extra = document.createElement("details");
    extra.innerHTML = '<summary>Stage layout and example timeline (view only)</summary><p>These settings change presentation only. Native records and timestamps remain unchanged.</p><label>Clock <select data-lw="clock"><option value="recorded">Recorded relationship history</option><option value="example">Example display timeline</option></select></label><textarea data-lw="presentation-json" aria-label="Stage and lane presentation JSON" rows="10" style="width:100%;font-family:monospace"></textarea><button data-lw="apply-presentation" type="button">Apply locally</button><div data-lw="presentation-error" role="status"></div>';
    controls.append(extra);
    const controlNodes = new Map([playback, controls].flatMap(mount => Array.from(mount.querySelectorAll("[data-lw]"), node => [node.dataset.lw, node])));
    const q = name => controlNodes.get(name);
    q("presentation-json").value = labwarePresentation ? JSON.stringify(labwarePresentation, null, 2) : "";
    q("clock").value = labwarePresentation?.clock || "recorded";
    q("clock").disabled = !labwarePresentation;
    q("clock").onchange = () => onLabwarePresentationChange?.({...clone(labwarePresentation), clock: q("clock").value}, getDefinition());
    q("apply-presentation").onclick = () => {
      try { const value = q("presentation-json").value.trim(); const next = value ? JSON.parse(value) : null;
        window.LabwarePresentation.prepare(sourcePayload, next);
        onLabwarePresentationChange?.(next, getDefinition());
      } catch (error) { q("presentation-error").textContent = error.message; }
    };
    q("clock-label").textContent = payload.meta.clock === "example_display_timeline" ? "Example display timeline" : "Recorded relationship history";
    q("slider").max = String(frames.length - 1);
    q("mode").value = view.content_mode; q("rate").value = String(view.replay.rate);
    q("historical").checked = view.visibility.historical_placements;
    q("empty").checked = view.visibility.empty_positions; q("autofit").checked = view.replay.fit_on_step;
    const dataById = new Map(payload.elements.nodes.map(item => [item.data.id, item.data]));
    const scanIds = new Set();
    payload.elements.edges.forEach(({data}) => {
      if (data.relationship_type !== "tube_scan") return;
      const source = dataById.get(data.source), target = dataById.get(data.target);
      const isTube = node => node?.category === "container" && node.type === "tube";
      if (isTube(source) && target && !isTube(target)) scanIds.add(data.target);
      if (isTube(target) && source && !isTube(source)) scanIds.add(data.source);
    });
    const allPanels = {}, allLanes = new Map();
    frames.forEach(frame => { Object.assign(allPanels, frame.panels); frame.parallel_lanes.lanes.forEach(lane => allLanes.set(lane.id, lane.label)); });
    const elements = payload.elements.nodes.map(({data}) => {
      const symbol = symbolFor(data, scanIds);
      return {data: {...data, label: "", ...(symbol ? {symbol_image: symbols[symbol]} : {})}, classes: "native-object" + (symbol ? " object-symbol symbol-" + symbol : "")};
    });
    payload.elements.edges.forEach(({data}) => elements.push({data: {...data}, classes: "native-edge"}));
    Object.entries(allPanels).forEach(([euid, panel]) => elements.push({data: {id: "view:panel:" + euid, panel_euid: euid, width: panel.width, height: panel.height, image: gridImage(panel, dataById.get(euid), 1)}, classes: "labware-panel", selectable: false}));
    (payload.presentation_stages || payload.changes).forEach((change, stageIndex) => elements.push({data: {id: "view:stage:" + stageIndex, stage: stageIndex, display_at: change.display_at, stage_x: change.x, stage_y: change.y, label: change.label + "\n" + (change.display_at || change.at)}, classes: "labware-stage", selectable: false, grabbable: false}));
    allLanes.forEach((label, id) => elements.push({data: {id: "view:lane:" + id, lane_id: id, label, width: 1, height: 1}, classes: "labware-lane", selectable: false, grabbable: false}));
    const cy = window.cytoscape({container, elements, layout: {name: "preset"}, minZoom: 0.01, maxZoom: 5, wheelSensitivity: 0.2,
      style: [
        {selector: "node", style: {"background-color": "#638eb7", width: size(40), height: size(40), label: "data(label)", color: "#ffffff", "font-size": DayhoffCytoscapeTypography.font(size(11)), "text-wrap": "wrap", "text-max-width": size(175), "text-valign": "top", "text-margin-y": -size(7), "text-outline-color": "#060b14", "text-outline-width": 1.5, "z-index": 5, "z-index-compare": "manual"}},
        {selector: 'node[type = "well"], node[type = "rack-slot"]', style: {shape: "ellipse", width: size(44), height: size(44), "background-color": "#21566d", "background-opacity": 1, "border-color": "#79d7ed", "border-width": 1.5, "font-size": DayhoffCytoscapeTypography.font(size(9)), "text-max-width": 72, "text-valign": "center", "text-margin-y": -20}},
        {selector: 'node[type = "rack-slot"]', style: {shape: "roundrectangle", width: size(48), height: size(48), "background-color": "#4b381f", "border-color": "#e9bc67", "border-style": "dashed"}},
        {selector: 'node[type = "rack-slot"][subtype = "multiple-occupant-rack-slot"]', style: {"background-color": "#51375e", "border-color": "#d9a2ed"}},
        {selector: "node.occupied-position", style: {label: ""}},
        {selector: 'node[category = "material"]', style: {shape: "ellipse", width: size(17), height: size(17), "background-color": "#ffd16a", "border-color": "#fff1bb", "border-width": size(1), "z-index": 9}},
        {selector: "node.parallel-content", style: {width: size(26), height: size(26), "text-valign": "bottom", "text-margin-y": size(8), "text-max-width": size(120)}},
        {selector: 'node[category = "data"]', style: {shape: "diamond", width: size(24), height: size(24), "background-color": "#9af1bd", "font-size": DayhoffCytoscapeTypography.font(size(9))}},
        {selector: 'node[category = "reference"]', style: {shape: "hexagon", width: size(110), height: size(38), "background-color": "#766caa", "border-color": "#d7c9ff", "border-width": 1.5, "font-size": DayhoffCytoscapeTypography.font(size(10))}},
        {selector: "node.object-symbol", style: {shape: "roundrectangle", width: size(48), height: size(64), "background-image": "data(symbol_image)", "background-fit": "contain", "background-opacity": 0, "border-width": 0, "text-max-width": size(160)}},
        {selector: "node.symbol-kit, node.symbol-package", style: {width: size(62), height: size(76), "font-size": DayhoffCytoscapeTypography.font(size(11))}},
        {selector: "node.symbol-tube", style: {width: size(34), height: size(48), "font-size": DayhoffCytoscapeTypography.font(size(9)), "text-max-width": size(85), "z-index": 7}},
        {selector: "node.grouped-tube", style: {"text-valign": "center", "text-margin-y": -22, "text-max-width": 76}},
        {selector: "node.labware-header", style: {width: size(8), height: size(8), "background-color": "#d3eaff", "text-halign": "right", "text-valign": "center", "text-justification": "left", "text-margin-x": size(9), "text-margin-y": 0, "text-max-width": 950, "font-size": DayhoffCytoscapeTypography.font(size(16)), "font-weight": "bold", "text-events": "yes", "z-index": 12}},
        {selector: ".qc-pass", style: {"border-color": "#8bffb2", "border-width": size(3)}},
        {selector: ".qc-fail", style: {"border-color": "#ff9fa6", "border-width": size(4), "border-style": "dashed", "background-color": "#92384a"}},
        {selector: ".qc-ambiguous", style: {"border-color": "#ffe08a", "border-width": size(4), "border-style": "dashed"}},
        {selector: "edge", style: {"z-index": 3, "z-index-compare": "manual", width: size(1.4), "line-color": "#d0b4ff", "target-arrow-color": "#d0b4ff", "target-arrow-shape": "triangle", "source-arrow-shape": "none", "curve-style": "bezier", opacity: 0.9, label: "", "font-size": DayhoffCytoscapeTypography.font(size(9)), color: "#f4f8ff", "text-background-color": "#060b14", "text-background-opacity": 0.95, "text-background-padding": 2}},
        {selector: 'edge[relationship_type = "DERIVED_FROM"], edge[relationship_type = "indexed_with"]', style: {"line-color": "#ffd16a", "target-arrow-color": "#ffd16a", width: size(2.4), opacity: 1}},
        {selector: 'edge[relationship_type = "contains"], edge[relationship_type = "HOLDS_MATERIAL"]', style: {"line-color": "#aac8e3", "target-arrow-color": "#aac8e3", width: size(0.8), opacity: 0.65}},
        {selector: "edge.ownership-visible", style: {"line-color": "#d5edff", "target-arrow-color": "#d5edff", width: size(2.5), opacity: 1, label: "held in", "text-rotation": "autorotate"}},
        {selector: ".labware-panel", style: {shape: "rectangle", width: "data(width)", height: "data(height)", "background-image": "data(image)", "background-fit": "contain", "background-opacity": 0, "border-width": 0, "z-index": 1}},
        {selector: ".labware-lane", style: {shape: "roundrectangle", width: "data(width)", height: "data(height)", "background-opacity": 0.04, "background-color": "#91b4d8", "border-color": "#89a7c7", "border-width": 2, "border-style": "dashed", "font-size": DayhoffCytoscapeTypography.font(size(24)), "text-max-width": size(800), "text-valign": "top", "text-margin-y": -size(15), "z-index": 0, events: "no"}},
        {selector: ".labware-stage", style: {width: 1, height: 1, "background-opacity": 0, "font-size": DayhoffCytoscapeTypography.font(size(16)), "text-max-width": size(1000), events: "no"}},
        {selector: ".placement-active", style: {"line-color": "#64fff0", "target-arrow-color": "#64fff0", width: size(3.5), opacity: 1, label: "data(placement_label)", "line-style": "solid"}},
        {selector: ".placement-historical", style: {"line-color": "#bdc8d6", "target-arrow-color": "#bdc8d6", width: size(1.5), opacity: 0.75, "line-style": "dashed", label: "data(placement_label)"}},
        {selector: ".placement-unknown", style: {"line-color": "#ffd16a", "target-arrow-color": "#ffd16a", "line-style": "dotted", label: "history unavailable", opacity: 1}},
        {selector: ".trace-on", style: {"border-width": size(4), "border-color": "#ffffff", "line-color": "#ffffff", "target-arrow-color": "#ffffff", opacity: 1}},
        {selector: ".trace-off", style: {opacity: 0.35}},
        {selector: ".frame-hidden", style: {display: "none"}},
        {selector: ":selected", style: {"border-width": size(3), "border-color": "#fff2a8", "line-color": "#fff2a8", "target-arrow-color": "#fff2a8", opacity: 1}},
      ]});
    const notices = new Set(payload.warnings);
    const inspector = document.createElement("aside");
    inspector.hidden = true;
    inspector.setAttribute("aria-label", "Selected native object or relationship");
    inspector.style.cssText = "position:absolute;right:14px;top:14px;z-index:20;width:min(390px,calc(100% - 28px));max-height:50%;overflow:auto;padding:12px;box-sizing:border-box;border:1px solid #a8d9ff;border-radius:8px;background:rgba(12,22,38,.98);color:#f5f8ff;font:calc(14px + var(--dayhoff-font-offset, 0px)) system-ui;overflow-wrap:anywhere";
    const closeInspector = document.createElement("button"), inspectorBody = document.createElement("div");
    closeInspector.type = "button"; closeInspector.textContent = "Close"; closeInspector.style.cssText = "float:right;margin:0 0 8px 8px";
    closeInspector.onclick = () => { inspector.hidden = true; };
    inspector.append(closeInspector, inspectorBody); container.append(inspector);
    if (payload.meta.truncated) notices.add("Projection truncated at the requested native graph bounds.");
    const allElementKeys = new Set([...payload.elements.nodes, ...payload.elements.edges].map(item => key(item.data)));
    [...view.group_offsets.map(item => item.group), ...view.node_offsets.map(item => item.node), ...view.visibility.hidden_nodes, ...view.visibility.hidden_edges].forEach(target => { if (!allElementKeys.has(key(target))) notices.add("Saved presentation selector unavailable: " + target.service_id + " / " + target.euid); });
    view.lanes.forEach(lane => { if (!allLanes.has(lane.lane_id)) notices.add("Saved lane unavailable: " + lane.lane_id); });
    const frameTimes = frames.map(frame => timestamp(frame.at));
    const replayAvailable = frames.length > 1 && frameTimes.every(time => time !== null);
    q("slider").disabled = !replayAvailable;
    q("rate").disabled = !replayAvailable;
    q("reset").disabled = !replayAvailable;
    q("history-message").textContent = payload.meta.clock === "example_display_timeline" ? payload.meta.timeline_explanation : replayAvailable
      ? (payload.meta.history_available ? "Replay follows recorded relationship timestamps." : "Replay shows recorded changes only; some native relationship history is unavailable.")
      : (frameTimes.every(time => time === null) ? "Static view: no native relationship history is available for replay."
        : frameTimes.some(time => time === null) ? "Static view: native relationship timestamps are incomplete; replay is unavailable."
        : "Static view: fewer than two timestamped relationship states are available for replay.");
    let index = frames.length - 1, timer = null, playing = false, applying = false, selection = null, drag = null;
    let clockTime = frameTimes[index], clockStarted = 0, clockRate = view.replay.rate;
    let traceRoot = null, pulseTimer = null, pulseOn = false;
    let viewportMode = view.viewport.mode;

    DayhoffCytoscapeTypography.observe(cy, zoom => {
      cy.batch(() => {
        cy.nodes(".labware-panel").forEach(node => {
          const id = node.data("panel_euid");
          const panel = frames[index].panels[id];
          if (panel) node.data("image", gridImage(panel, dataById.get(id), zoom));
        });
      });
    });

    const targetFor = data => ({service_id: data.service_id, euid: data.euid});
    const targetKey = euid => key(dataById.get(euid));
    function changed() { if (onPresentationChange) onPresentationChange(getDefinition()); }
    function stopTimer() { if (timer !== null) clearTimeout(timer); timer = null; }
    function captureClock() {
      if (playing && clockTime !== null) clockTime += BigInt(Math.round((performance.now() - clockStarted) * clockRate * 1000000));
      clockStarted = performance.now();
    }
    function pause() { captureClock(); stopTimer(); playing = false; q("play").textContent = "Play"; }
    function scheduleNext() {
      if (!playing) return;
      const next = index + 1;
      if (next >= frames.length) { pause(); return; }
      captureClock();
      const delay = Math.max(0, Number(frameTimes[next] - clockTime) / 1000000 / clockRate);
      timer = setTimeout(() => { timer = null; captureClock(); if (clockTime < frameTimes[next]) { scheduleNext(); return; }
        const elapsed = clockTime; show(next, view.replay.fit_on_step); clockTime = elapsed; scheduleNext();
      }, Math.min(delay, 2147483647));
    }
    function fit() { applying = true; cy.fit(cy.elements(":visible"), 65); applying = false; viewportMode = "fit"; q("viewport-message").textContent = "Whole graph overview. Zoom in or use Focus labware to read individual objects."; }
    function focusLabware() {
      const frame = frames[index], root = cy.getElementById(payload.meta.start_euid);
      let group = frame.group_for[payload.meta.start_euid], focus = root;
      if (root.data("type") === "workset") {
        const groups = Object.keys(frame.groups).filter(euid => cy.getElementById(euid).visible());
        groups.sort((a, b) => frame.positions[a].x - frame.positions[b].x || frame.positions[a].y - frame.positions[b].y);
        group = groups[0];
      }
      if (group) {
        focus = cy.collection(frame.groups[group].map(euid => cy.getElementById(euid)[0])).filter(":visible");
        if (frame.panels[group]) focus = focus.union(cy.getElementById("view:panel:" + group));
      } else if (root.data("type") !== "workset") {
        focus = root.closedNeighborhood().filter(":visible");
      }
      applying = true;
      cy.fit(focus, 65);
      cy.zoom(Math.min(cy.zoom(), 1));
      cy.center(focus);
      applying = false;
      viewportMode = "fixed";
      q("viewport-message").textContent = "Focused labware view. Pan to follow the timeline, or choose Fit all for the complete graph.";
    }
    function zoom(factor) {
      cy.zoom({level: cy.zoom() * factor, renderedPosition: {x: cy.width() / 2, y: cy.height() / 2}});
      q("viewport-message").textContent = "Pan to follow the timeline; Fit all shows the complete graph.";
    }
    function laneTransforms(presentation) {
      const result = new Map(), native = presentation.lanes;
      const listed = view.lanes.map(item => item.lane_id).filter(id => native.some(lane => lane.id === id));
      const order = [...listed, ...native.map(lane => lane.id).filter(id => !listed.includes(id))];
      let y = native.length ? Math.min(...native.map(lane => lane.y - lane.height / 2)) : 0;
      order.forEach(id => {
        const lane = native.find(item => item.id === id), saved = view.lanes.find(item => item.lane_id === id);
        const delta = saved ? saved.delta : point();
        result.set(id, {x: delta.x, y: y + lane.height / 2 - lane.y + delta.y, visible: saved ? saved.visible : true});
        y += lane.height + 160;
      });
      return result;
    }
    function labelFor(data, parallel, header, groupedTube) {
      if (data.category === "material" && !parallel) return "";
      if (header) return [view.labels.includes("name") ? data.name : "",
        [view.labels.includes("euid") ? data.euid : "", view.labels.includes("type") ? data.type + "/" + data.subtype : ""].filter(Boolean).join(" · ")].filter(Boolean).join("\n");
      if (groupedTube) return view.labels.includes("euid") ? data.euid : (view.labels.includes("name") ? data.name : "");
      const labels = [];
      if (view.labels.includes("name") && !data.fixed_position) labels.push(data.name);
      if (view.labels.includes("euid")) labels.push(data.euid);
      if (view.labels.includes("type") && !data.fixed_position) labels.push(data.type ? [data.type, data.subtype].filter(Boolean).join("/") : data.record_type);
      if (view.labels.includes("position") && data.position) labels.push(data.position.row + data.position.column);
      return labels.filter(Boolean).join("\n");
    }
    function show(next, shouldFit = false) {
      index = Math.max(0, Math.min(frames.length - 1, next)); clockTime = frameTimes[index]; clockStarted = performance.now();
      const frame = frames[index], parallel = view.content_mode === "parallel";
      const presentation = parallel ? frame.parallel_lanes : frame;
      const transforms = laneTransforms(presentation);
      const visible = new Set(frame.visible_node_euids), edgeIds = new Set(frame.visible_edge_euids);
      const active = new Set(frame.active_placement_euids), historical = new Set(frame.historical_placement_euids), unknown = new Set(frame.unknown_placement_euids);
      const empty = new Set(frame.empty_position_euids), hiddenNodes = new Set(view.visibility.hidden_nodes.map(key)), hiddenEdges = new Set(view.visibility.hidden_edges.map(key));
      const hiddenGroups = new Set(Object.keys(frame.groups).filter(euid => hiddenNodes.has(targetKey(euid))));
      applying = true;
      cy.batch(() => {
        cy.nodes(".native-object").forEach(node => {
          const data = node.data(), euid = data.id, group = frame.group_for[euid];
          const lane = transforms.get(presentation.node_lanes[euid]);
          const hidden = !visible.has(euid) || hiddenNodes.has(key(data)) || hiddenGroups.has(group) || (lane && !lane.visible) || (!view.visibility.empty_positions && empty.has(euid));
          node.toggleClass("frame-hidden", Boolean(hidden));
          const base = presentation.positions[euid];
          if (base) {
            const gd = group ? (groupOffsets.get(targetKey(group)) || point()) : point();
            let nd = nodeOffsets.get(key(data)) || point();
            if ((data.fixed_position || frame.groups[euid]) && nodeOffsets.has(key(data))) { nd = point(); notices.add(data.euid + ": independent offset is unsupported for a fixed position or containing group; use the group offset"); }
            if (data.category === "material" && !parallel) nd = point();
            // Reserve room for the larger column labels inside the same fixed grid.
            const gridInset = frame.panels[group]?.geometry && euid !== group && (data.category !== "material" || !parallel) ? 16 : 0;
            node.position({x: base.x + gd.x + nd.x + (lane ? lane.x : 0), y: base.y + gridInset + gd.y + nd.y + (lane ? lane.y : 0)});
          }
          const header = Boolean(frame.panels[euid]), groupedTube = data.type === "tube" && group && group !== euid;
          node.toggleClass("labware-header", header);
          node.toggleClass("grouped-tube", Boolean(groupedTube));
          node.toggleClass("occupied-position", data.type === "rack-slot" && !empty.has(euid));
          node.toggleClass("parallel-content", parallel && data.category === "material");
          node.data("label", labelFor(data, parallel, header, groupedTube));
          const qc = frame.qc_states[euid]; ["pass", "fail", "ambiguous"].forEach(value => node.toggleClass("qc-" + value, qc === value));
          const groupRoot = frame.groups[euid];
          const movable = Boolean(data.euid) && (Boolean(groupRoot) || (!data.fixed_position && ((!group && !frame.panels[euid]) || (parallel && data.category === "material"))));
          if (movable) node.grabify(); else node.ungrabify();
        });
        cy.nodes(".labware-panel").forEach(node => {
          const euid = node.data("panel_euid"), panel = presentation.panels[euid];
          node.toggleClass("frame-hidden", !panel || cy.getElementById(euid).hasClass("frame-hidden"));
          if (panel) {
            const delta = groupOffsets.get(targetKey(euid)) || point(), lane = transforms.get(presentation.node_lanes[euid]);
            if (node.data("width") !== panel.width || node.data("height") !== panel.height) {
              node.data({width: panel.width, height: panel.height, image: gridImage(panel, dataById.get(euid), cy.zoom())});
            }
            node.position({x: panel.x + delta.x + (lane ? lane.x : 0), y: panel.y + delta.y + (lane ? lane.y : 0)});
          }
        });
        cy.nodes(".labware-stage").forEach(node => {
          node.toggleClass("frame-hidden", payload.presentation_stages ? (payload.meta.clock === "example_display_timeline" && Date.parse(node.data("display_at")) > Date.parse(frame.at)) : node.data("stage") > index);
          node.position(payload.presentation_stages ? {x: node.data("stage_x"), y: node.data("stage_y")} : {x: node.data("stage") * 1200 + 450, y: presentation.stage_y});
        });
        cy.nodes(".labware-lane").forEach(node => {
          const lane = presentation.lanes.find(item => item.id === node.data("lane_id"));
          const transform = lane ? transforms.get(lane.id) : null;
          node.toggleClass("frame-hidden", !parallel || !lane || !transform.visible);
          if (lane) { node.data({label: lane.label, width: lane.width, height: lane.height}); node.position({x: lane.x + transform.x, y: lane.y + transform.y}); }
        });
        cy.edges().forEach(edge => {
          const data = edge.data();
          edge.toggleClass("frame-hidden", !edgeIds.has(data.id) || hiddenEdges.has(key(data)) || view.visibility.hidden_relationship_types.includes(data.relationship_type) || (!view.visibility.historical_placements && historical.has(data.id)) || edge.source().hasClass("frame-hidden") || edge.target().hasClass("frame-hidden"));
          edge.toggleClass("placement-active", active.has(data.id)); edge.toggleClass("placement-historical", historical.has(data.id)); edge.toggleClass("placement-unknown", unknown.has(data.id));
          edge.toggleClass("ownership-visible", parallel && data.relationship_type === "HOLDS_MATERIAL");
          const address = data.position ? data.position.row + data.position.column : "unassigned";
          edge.data("placement_label", (active.has(data.id) ? "Active: " : "Historical: ") + address);
        });
      });
      applying = false;
      q("slider").value = String(index); q("time").textContent = frame.at === null ? frame.label : "Step " + (index+1) + "/" + frames.length + " · " + frame.label + " · " + frame.at + (frame.recorded_at ? " · Recorded: " + frame.recorded_at : "");
      q("prev").disabled = !replayAvailable || index === 0; q("next").disabled = !replayAvailable || index === frames.length-1;
      q("play").disabled = !replayAvailable;
      q("warnings").textContent = [...notices].join("\n");
      if (selection) detailContainer.textContent = selection.visible() ? selectionText(selection) : "The selected identity is not visible at this step.";
      if (selection && !selection.visible()) inspector.hidden = true;
      if (selection && selection.visible()) renderSelection(selection);
      if (traceRoot) updatePulse();
      if (shouldFit) fit();
    }
    function renderLaneControls() {
      q("lanes").replaceChildren();
      const order = [...view.lanes.map(item => item.lane_id), ...allLanes.keys()].filter((id, index, list) => list.indexOf(id) === index && allLanes.has(id));
      order.forEach((id, index) => {
        const row = document.createElement("label"); row.style.cssText = "display:inline-flex;align-items:center;gap:5px;margin:6px 12px 6px 0";
        const checkbox = document.createElement("input"); checkbox.type = "checkbox"; checkbox.checked = view.lanes.find(item => item.lane_id === id)?.visible !== false;
        const up = document.createElement("button"); up.type = "button"; up.textContent = "Move lane up"; up.disabled = index === 0;
        function materialize() { view.lanes = order.map(laneId => view.lanes.find(item => item.lane_id === laneId) || {lane_id: laneId, visible: true, delta: point()}); }
        checkbox.onchange = () => { materialize(); view.lanes.find(item => item.lane_id === id).visible = checkbox.checked; show(currentIndex(), false); changed(); };
        up.onclick = () => { materialize(); [view.lanes[index-1], view.lanes[index]] = [view.lanes[index], view.lanes[index-1]]; renderLaneControls(); show(currentIndex(), true); changed(); };
        row.append(checkbox, allLanes.get(id), up); q("lanes").append(row);
      });
    }
    function currentIndex() { return index; }
    [...new Set(payload.elements.edges.map(item => item.data.relationship_type))].sort().forEach(type => {
      const label = document.createElement("label"); label.style.cssText = "display:inline-flex;gap:4px;margin:5px 12px 5px 0";
      const checkbox = document.createElement("input"); checkbox.type = "checkbox"; checkbox.checked = !view.visibility.hidden_relationship_types.includes(type);
      checkbox.onchange = () => { view.visibility.hidden_relationship_types = view.visibility.hidden_relationship_types.filter(item => item !== type); if (!checkbox.checked) view.visibility.hidden_relationship_types.push(type); show(index); changed(); };
      label.append(checkbox, type); q("relations").append(label);
    });
    function selectionText(element) {
      const data = element.data();
      return (data.euid || "Display boundary (no native EUID)") + "\nOwner: " + (data.service_id || "unresolved") + "\n" + (element.isEdge() ? data.child_euid + " → " + data.parent_euid + "\n" + data.relationship_type + "\nCreated: " + data.created_at + (data.closed_at ? "\nClosed: " + data.closed_at : "") : data.category + "/" + data.type + "/" + data.subtype + "/" + data.version + "\nNative revision: " + (data.record_revision ?? "not supplied by owner projection"));
    }
    function renderSelection(element) {
      const data = element.data(); detailContainer.replaceChildren();
      const heading = document.createElement("strong"); heading.textContent = data.name || data.relationship_type;
      const link = document.createElement(data.object_url ? "a" : "span");
      if (data.object_url) { link.href = new URL(data.object_url, data.owner_origin || ownerOrigin).href; link.target = "_blank"; link.rel = "noopener"; }
      link.textContent = data.object_url ? "Open " + data.euid + " in owning service" : "No owning-service link is available for this display boundary";
      const info = document.createElement("pre"); info.style.cssText = "white-space:pre-wrap;overflow-wrap:anywhere"; info.textContent = selectionText(element);
      detailContainer.append(heading, document.createElement("br"), link, info);
      if (element.isNode()) {
        const relations = document.createElement("details"), summary = document.createElement("summary");
        summary.textContent = "Visible native relationships"; relations.append(summary);
        element.connectedEdges(".native-edge:visible").forEach(edge => {
          const row = document.createElement("div"), href = edge.data("object_url"), link = document.createElement(href ? "a" : "span"); link.textContent = edge.data("euid") || "Display relationship"; if (href) { link.href = new URL(href, edge.data("owner_origin") || ownerOrigin).href; link.target = "_blank"; link.rel = "noopener"; }
          row.append(edge.data("child_euid") + " → " + edge.data("parent_euid") + " · " + edge.data("relationship_type") + " · ", link); relations.append(row);
        }); detailContainer.append(relations);
        const body = document.createElement("pre"); body.style.cssText = "white-space:pre-wrap;overflow-wrap:anywhere";
        body.textContent = JSON.stringify({properties: data.properties, external_refs: data.external_refs, external_identifiers: data.external_identifiers}, null, 2);
        detailContainer.append(body);
        if (data.type === "pool" && manifestPath) ["json", "csv", "tsv"].forEach(format => { const a = document.createElement("a"); a.href = manifestPath(data.euid) + "?format=" + format; a.textContent = "Traceability " + format.toUpperCase() + "  "; a.target = "_blank"; a.rel = "noopener"; detailContainer.append(a); });
      }
      inspectorBody.replaceChildren(...Array.from(detailContainer.childNodes, node => node.cloneNode(true)));
    }
    function stopPulse() { if (pulseTimer !== null) clearTimeout(pulseTimer); pulseTimer = null; traceRoot = null; cy.elements().removeClass("trace-on trace-off"); }
    function updatePulse() {
      cy.elements().removeClass("trace-on trace-off");
      if (!traceRoot) return;
      const found = new Set([traceRoot]), bySource = new Map(), byTarget = new Map();
      const visibleEdges = cy.edges(".native-edge:visible");
      visibleEdges.forEach(edge => {
        const source = edge.source().id(), target = edge.target().id();
        if (!bySource.has(source)) bySource.set(source, []);
        if (!byTarget.has(target)) byTarget.set(target, []);
        bySource.get(source).push(edge); byTarget.get(target).push(edge);
      });
      [[bySource, "target"], [byTarget, "source"]].forEach(([adjacent, endpoint]) => {
        const seen = new Set([traceRoot]), pending = [traceRoot];
        while (pending.length) { const current = pending.shift(); (adjacent.get(current) || []).forEach(edge => {
          const next = edge[endpoint](); found.add(edge.id()); found.add(next.id());
          if (!seen.has(next.id())) { seen.add(next.id()); pending.push(next.id()); }
        }); }
      });
      cy.collection([...found].map(id => cy.getElementById(id)[0])).addClass(pulseOn ? "trace-on" : "trace-off");
    }
    function pulse(euid) { stopPulse(); traceRoot = euid; const tick = () => { if (!traceRoot) return; pulseOn = !pulseOn; updatePulse(); pulseTimer = setTimeout(tick, 550); }; tick(); }
    cy.on("tap", ".native-object, .native-edge, .labware-panel", event => {
      selection = event.target.hasClass("labware-panel") ? cy.getElementById(event.target.data("panel_euid")) : event.target;
      renderSelection(selection);
      inspector.hidden = false;
    });
    cy.on("dbltap", ".native-object, .labware-panel", event => { const euid = event.target.data("panel_euid") || event.target.id(); if (traceRoot === euid) stopPulse(); else pulse(euid); });
    cy.on("grab", ".native-object, .labware-panel", event => {
      pause(); const node = event.target, euid = node.data("panel_euid") || node.id();
      const isGroup = Boolean(frames[index].groups[euid]), map = isGroup ? groupOffsets : nodeOffsets, k = targetKey(euid);
      drag = {node, euid, map, key: k, start: {...node.position()}, delta: {...(map.get(k) || point())}};
    });
    cy.on("drag", ".native-object, .labware-panel", event => {
      if (!drag || event.target !== drag.node) return;
      const position = event.target.position(); drag.map.set(drag.key, {x: drag.delta.x + position.x - drag.start.x, y: drag.delta.y + position.y - drag.start.y}); show(index);
    });
    cy.on("dragfree", ".native-object, .labware-panel", () => { if (drag) { drag = null; changed(); } });
    cy.on("pan zoom", () => { if (!applying) { viewportMode = "fixed"; changed(); } });
    q("mode").onchange = () => { pause(); view.content_mode = q("mode").value; const url = new URL(location.href); url.searchParams.set("labware_view", view.content_mode); history.replaceState({}, "", url); show(index, true); changed(); };
    q("historical").onchange = () => { view.visibility.historical_placements = q("historical").checked; show(index); changed(); };
    q("empty").onchange = () => { view.visibility.empty_positions = q("empty").checked; show(index); changed(); };
    q("autofit").onchange = () => { view.replay.fit_on_step = q("autofit").checked; changed(); };
    q("hide").onclick = () => { if (!selection || !selection.data("euid")) return; const field = selection.isNode() ? "hidden_nodes" : "hidden_edges"; const target = targetFor(selection.data()); if (!view.visibility[field].some(item => key(item) === key(target))) view.visibility[field].push(target); show(index); changed(); };
    q("restore").onclick = () => { view.visibility.hidden_nodes = []; view.visibility.hidden_edges = []; view.visibility.hidden_relationship_types = []; view.lanes.forEach(lane => { lane.visible = true; }); q("relations").querySelectorAll("input").forEach(input => { input.checked = true; }); renderLaneControls(); show(index, true); changed(); };
    q("trace").onclick = stopPulse;
    q("reset").onclick = () => { pause(); show(0, true); };
    q("prev").onclick = () => { pause(); show(index-1, view.replay.fit_on_step); };
    q("next").onclick = () => { pause(); show(index+1, view.replay.fit_on_step); };
    q("slider").oninput = () => { pause(); show(Number(q("slider").value), view.replay.fit_on_step); };
    q("fit").onclick = () => { fit(); changed(); };
    q("focus").onclick = () => { focusLabware(); changed(); };
    q("zoom-in").onclick = () => zoom(1.5);
    q("zoom-out").onclick = () => zoom(1 / 1.5);
    q("play").onclick = () => { if (playing) { pause(); return; } if (index === frames.length-1) show(0, true); clockStarted = performance.now(); playing = true; q("play").textContent = "Pause"; scheduleNext(); };
    q("rate").onchange = () => { captureClock(); stopTimer(); clockRate = Number(q("rate").value); view.replay.rate = clockRate; clockStarted = performance.now(); scheduleNext(); changed(); };
    q("download").onclick = () => { const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], {type: "application/json"})); const link = document.createElement("a"); link.href = url; link.download = payload.meta.start_euid + "-labware.json"; link.click(); URL.revokeObjectURL(url); };
    function serializeOffsets(map, field) { return [...map.entries()].map(([value, delta]) => { const [service_id, euid] = value.split("\u0000"); return {[field]: {service_id, euid}, delta: {...delta}}; }); }
    function getDefinition() { return {...clone(view), group_offsets: serializeOffsets(groupOffsets, "group"), node_offsets: serializeOffsets(nodeOffsets, "node"), viewport: viewportMode === "fit" ? {mode: "fit"} : {mode: "fixed", pan: {...cy.pan()}, zoom: cy.zoom()}}; }
    renderLaneControls(); show(index, Boolean(savedDefinition) && view.viewport.mode === "fit");
    if (!savedDefinition) focusLabware();
    else if (view.viewport.mode === "fixed") { applying = true; cy.viewport({pan: view.viewport.pan, zoom: view.viewport.zoom}); applying = false; }
    const resizeObserver = new ResizeObserver(() => {
      cy.resize();
      if (viewportMode === "fit") fit();
    });
    resizeObserver.observe(container);
    return {cy, show, getDefinition, getLabwarePresentation: () => labwarePresentation ? clone(labwarePresentation) : null, get viewMode() { return view.content_mode; }, destroy() { pause(); stopPulse(); resizeObserver.disconnect(); inspector.remove(); playback.remove(); controls.remove(); cy.destroy(); }};
  }
  window.BloomLabwareView = {render, defaultDefinition: definition};
})();
