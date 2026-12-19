/* Application view attributes. Native objects, edges and timestamps are immutable
 * inputs. Display stages and illustrative times never become lineage facts. */
(() => {
  "use strict";
  const clone = value => JSON.parse(JSON.stringify(value));
  const key = target => target.service_id + "\u0000" + target.euid;
  function prepare(source, settings) {
    if (!settings) return source;
    if (settings.contract !== "dayhoff.labware-presentation/v1") throw new Error("Unsupported labware presentation contract");
    const payload = clone(source), stages = new Map(settings.stages.map((stage, index) => [stage.id, {...stage, index}]));
    const lanes = new Map(settings.lanes.map(lane => [lane.id, lane]));
    const placements = new Map(settings.placements.map(item => [key(item.target), item]));
    const nodes = new Map(payload.elements.nodes.map(item => [item.data.id, item.data]));
    const references = new Map(payload.elements.nodes.filter(item => item.data.euid && item.data.service_id).map(item => [item.data.euid, item.data]));
    const edges = new Map(payload.elements.edges.map(item => [item.data.id, item.data]));
    const selected = id => {
      const node = nodes.get(id);
      if (!node) return null;
      // Federation renders an opaque identifier as a boundary, not as another
      // native object. Its persisted reference still owns its saved placement.
      const reference = node.record_type === "external_identifier" ? references.get(node.external_reference_euid) : null;
      return placements.get(key(reference || node));
    };
    const exposed = new Map(settings.exposures.map(item => [key(item.target), item.stage_id]));
    // Do not coerce a missing operation into a fabricated identity. Match its
    // explicitly selected native timestamp without losing sub-millisecond data.
    const recordedKey = value => value.replace(/Z$/, "+00:00");
    const opTimes = new Map(settings.operation_times.filter(item => item.operation_id !== null).map(item => [item.service_id + "\u0000" + item.operation_id, item.stage_id]));
    const changeTimes = new Map(settings.operation_times.filter(item => item.operation_id === null).map(item => [item.service_id + "\u0000" + recordedKey(item.recorded_at), item.stage_id]));
    const notices = new Set(payload.warnings);
    const stageTime = id => { const stage = stages.get(id); if (!stage) throw new Error("Presentation names an unavailable stage: " + id); return stage.display_at; };
    const stageWidths = new Map(settings.stages.map(stage => [stage.id, 320]));
    payload.frames.forEach(frame => Object.entries(frame.panels).forEach(([id, panel]) => {
      const place = selected(id); if (place) stageWidths.set(place.stage_id, Math.max(stageWidths.get(place.stage_id), panel.width + Math.max(0, place.x_offset)));
    }));
    let left = 0;
    const stageLeft = new Map(settings.stages.map(stage => { const x = left; left += stageWidths.get(stage.id) + 100; return [stage.id, x]; }));

    function compact(frame, layout) {
      const deltas = new Map();
      for (const [id, position] of Object.entries(layout.positions)) {
        const place = selected(id);
        if (!place) continue;
        const lane = lanes.get(place.lane_id);
        if (!lane) throw new Error("Presentation names an unavailable lane: " + place.lane_id);
        deltas.set(id, {x: stageLeft.get(place.stage_id) + 50 + place.x_offset - position.x,
          y: lane.y + place.y_offset + place.order * 180 + 50 - position.y});
      }
      // Use the recorded current containing group. A tube's earlier rack never
      // pulls that tube out of its currently active group.
      for (const [id, group] of Object.entries(frame.group_for)) if (deltas.has(group)) deltas.set(id, deltas.get(group));
      // QC belongs alongside its actual measured target, not an inferred stage.
      for (const {data: edge} of payload.elements.edges) {
        if (["measurement_of_well", "measurement_of_material"].includes(edge.relationship_type) && deltas.has(edge.target) && !deltas.has(edge.source)) deltas.set(edge.source, deltas.get(edge.target));
      }
      for (const [id, delta] of deltas) {
        if (layout.positions[id]) { layout.positions[id].x += delta.x; layout.positions[id].y += delta.y; }
        if (layout.panels[id]) { layout.panels[id].x += delta.x; layout.panels[id].y += delta.y; }
      }
      layout.stage_y = -140;
    }

    if (settings.clock === "example") {
      let previous = -Infinity;
      const timeline = payload.frames.map((frame, order) => {
        const id = frame.operation_id === null
          ? changeTimes.get("bloom\u0000" + recordedKey(frame.at))
          : opTimes.get("bloom\u0000" + frame.operation_id);
        if (!id) throw new Error("Example timeline has no explicit stage for native change: " + (frame.operation_id ?? frame.at));
        const at = stageTime(id), time = Date.parse(at);
        if (time < previous) throw new Error("Example times must preserve the order of native Bloom operations");
        previous = time;
        return {...frame, recorded_at: frame.at, at, display_stage_id: id, order};
      });
      // Extra view-only stage stops can reveal existing downstream records.
      // They have no native operation identity and are labeled accordingly.
      const baseFrames = timeline.slice();
      for (const stage of settings.stages) {
        if (timeline.some(frame => Date.parse(frame.at) === Date.parse(stage.display_at))) continue;
        const time = Date.parse(stage.display_at);
        const prior = baseFrames.filter(frame => Date.parse(frame.at) <= time).at(-1);
        if (!prior) continue;
        timeline.push({...clone(prior), at: stage.display_at, recorded_at: null,
          label: stage.label + " (view-only stage)", operation_id: null, display_stage_id: stage.id,
          order: source.frames.length + stage.index});
      }
      timeline.sort((a, b) => Date.parse(a.at) - Date.parse(b.at) || a.order - b.order);
      const groupFor = source.frames.at(-1).group_for;
      function exposure(id, edge = false) {
        const data = (edge ? edges : nodes).get(id);
        if (!data) return null;
        let stage = exposed.get(key(data));
        if (!stage && !edge) stage = selected(id)?.stage_id || selected(groupFor[id])?.stage_id;
        return stage ? Date.parse(stageTime(stage)) : null;
      }
      timeline.forEach((frame, index) => {
        const time = Date.parse(frame.at);
        frame.index = index;
        frame.visible_node_euids = frame.visible_node_euids.filter(id => exposure(id) === null || exposure(id) <= time);
        const visible = new Set(frame.visible_node_euids);
        frame.visible_edge_euids = frame.visible_edge_euids.filter(id => {
          const edge = edges.get(id);
          return edge && visible.has(edge.source) && visible.has(edge.target) && (exposure(id, true) === null || exposure(id, true) <= time);
        });
      });
      payload.frames = timeline;
      payload.meta.clock = "example_display_timeline";
      payload.meta.timeline_explanation = "Example display timeline. Stage times and durations are presentation only; native timestamps and operation identities remain unchanged and inspectable. Switch to recorded history to see original timing.";
    }
    if (settings.compact) payload.frames.forEach(frame => {
      compact(frame, frame);
      const positions = clone(frame.positions), material = Object.keys(positions).filter(id => nodes.get(id)?.category === "material");
      const nonmaterial = Object.keys(positions).filter(id => !material.includes(id));
      const extents = nonmaterial.map(id => [positions[id].x - 150, positions[id].x + 150, positions[id].y - 100, positions[id].y + 100]);
      Object.values(frame.panels).forEach(panel => extents.push([panel.x-panel.width/2, panel.x+panel.width/2, panel.y-panel.height/2, panel.y+panel.height/2]));
      if (extents.length) {
        const left = Math.min(...extents.map(e => e[0])) - 100, right = Math.max(...extents.map(e => e[1])) + 100;
        const top = Math.min(...extents.map(e => e[2])) - 100, bottom = Math.max(...extents.map(e => e[3])) + 100;
        const materialTop = material.length ? Math.min(...material.map(id => positions[id].y)) : 0;
        material.forEach(id => { positions[id].y += bottom + 300 - materialTop; });
        const contentBottom = material.length ? Math.max(...material.map(id => positions[id].y)) + 120 : bottom + 400;
        const lane = (id, label, lo, hi) => ({id, label, x: (left+right)/2, y: (lo+hi)/2, width: right-left, height: hi-lo});
        frame.parallel_lanes = {positions, panels: clone(frame.panels), stage_y: top-120,
          node_lanes: Object.fromEntries(Object.keys(positions).map(id => [id, material.includes(id) ? "contents" : "containers"])),
          lanes: [lane("containers", "CONTAINERS AND LINKED RECORDS", top, bottom), lane("contents", "MATERIAL PORTIONS", bottom+160, contentBottom)]};
      }
    });
    payload.presentation_stages = settings.stages.map(stage => ({...stage, x: stageLeft.get(stage.id) + stageWidths.get(stage.id) / 2, y: -140}));
    payload.warnings = [...notices];
    return payload;
  }
  window.LabwarePresentation = {prepare};
})();
