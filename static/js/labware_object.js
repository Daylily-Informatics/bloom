(() => {
  "use strict";
  const {config, request, text, objectLink, actionLink, coordinates} = window.BloomAPI;
  const euid = document.getElementById("object-euid").textContent;
  const status = document.getElementById("object-status");
  async function load() {
    try {
      const object = await request(config.labware_api_base + "/objects/" + encodeURIComponent(euid));
      document.getElementById("object-title").textContent = object.name || object.type || "Native object";
      const identity = document.getElementById("object-identity");
      for (const [label, value] of [["Record kind",object.record_type],["Template coordinates",coordinates(object)],["Revision",object.record_revision],["Status",object.bstatus],["Tenant",object.tenant_id],["Issuer",object.issuer_app_code],["Created",object.created_dt],["Modified",object.modified_dt]]) {
        identity.append(text("dt", label), text("dd", value === null ? "None recorded" : String(value)));
      }
      document.getElementById("object-properties").textContent = JSON.stringify(object.json_addl?.properties ?? {}, null, 2);
      document.getElementById("object-response").textContent = JSON.stringify(object, null, 2);
      const actions = document.getElementById("object-actions");
      if (object.record_type === "instance" && object.category !== "reference") {
        const dag = text("a", "Labware provenance", "btn btn-primary"); dag.href = "/dindex2?" + new URLSearchParams({start_euid:euid, layout:"labware"}); actions.append(dag);
        if (config.can_write) actions.append(actionLink("properties", euid, "Correct properties", {revision:String(object.record_revision)}));
        if (config.can_write && object.category === "container" && ["tube","well","flowcell"].includes(object.type)) actions.append(actionLink("materials", euid, "Fill this holder"), actionLink("transfers", euid, "Transfer from this holder"));
        if (config.can_write && object.type === "tube") actions.append(actionLink("placements", euid, "Place this tube"));
        if (config.can_write && object.type === "well") actions.append(actionLink("qc-results", euid, "Record QC"), actionLink("index-associations", euid, "Associate index"));
        if (config.can_write && object.type === "workset") actions.append(actionLink("workset-members", euid, "Add members"));
        if (config.can_write) actions.append(actionLink("external-references", euid, "Attach external reference"));
        if (object.type === "pool" && object.category === "material") {
          for (const format of ["json","csv","tsv"]) { const link = text("a", "Manifest " + format.toUpperCase(), "btn btn-outline"); link.href = config.labware_api_base + "/pools/" + encodeURIComponent(euid) + "/manifest?format=" + format; actions.append(link); }
        }
      }
      if (config.can_write) actions.append(actionLink("print", euid, "Label request"));
      if (object.record_type === "lineage") {
        const relationships = document.getElementById("object-relationships");
        relationships.append(text("h3", object.relationship_type), text("p", "Provenance arrow: child → parent"));
        const endpoints = document.createElement("p"); endpoints.append(objectLink(object.child_euid), document.createTextNode(" → "), objectLink(object.parent_euid)); relationships.append(endpoints);
      }
      status.textContent = "Current authorized native record. Recorded relationships and revisions retain their own history.";
    } catch (error) { status.textContent = error.message; status.className = "labware-error"; }
  }
  load();
})();
