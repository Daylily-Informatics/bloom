(() => {
  "use strict";
  const {config, request, text, objectLink, showResult, showError, coordinates} = window.BloomAPI;
  const open = document.getElementById("open-object");
  open.addEventListener("submit", event => {
    event.preventDefault();
    const euid = open.elements.euid.value.trim(); if (!euid) return;
    location.href = event.submitter?.value === "dag" ? "/dindex2?" + new URLSearchParams({start_euid:euid, layout:"labware"}) : "/objects/" + encodeURIComponent(euid);
  });
  const positionForm = document.getElementById("position-lookup"), positionResult = document.getElementById("position-result");
  positionForm.elements.unassigned.addEventListener("change", () => {
    const unassigned = positionForm.elements.unassigned.checked;
    for (const key of ["row", "column"]) { positionForm.elements[key].disabled = unassigned; positionForm.elements[key].required = !unassigned; }
  });
  positionForm.addEventListener("submit", async event => {
    event.preventDefault();
    try {
      positionResult.replaceChildren(text("p", "Loading the permanent position and its current occupants…"));
      const query = new URLSearchParams();
      if (!positionForm.elements.unassigned.checked) {
        query.set("row", positionForm.elements.row.value.trim()); query.set("column", positionForm.elements.column.value.trim());
      }
      const position = await request(config.labware_api_base + "/positions/" + encodeURIComponent(positionForm.elements.parent_euid.value.trim()) + "?" + query);
      const occupants = await request(config.labware_api_base + "/occupants/" + encodeURIComponent(position.object.euid));
      showResult(positionResult, {position, occupants}, occupants.occupants.length ? "Recorded occupants" : "This recorded position is empty.");
    } catch (error) { showError(positionResult, error); }
  });
  const templateForm = document.getElementById("template-lookup"), templateResult = document.getElementById("template-result");
  templateForm.addEventListener("submit", async event => {
    event.preventDefault();
    try {
      templateResult.replaceChildren(text("p", "Loading instances of the selected exact template…"));
      const result = await request(config.labware_api_base + "/instances?" + new URLSearchParams({template_code:templateForm.elements.template_code.value}));
      templateResult.replaceChildren(text("p", result.objects.length + " active instances"));
      const list = text("ul", "", "labware-list");
      result.objects.forEach(item => { const row = text("li", ""); row.append(objectLink(item.euid, (item.name || item.type) + " · " + item.euid)); list.append(row); });
      templateResult.append(list);
    } catch (error) { showError(templateResult, error); }
  });
  async function catalog() {
    const status = document.getElementById("catalog-status"), list = document.getElementById("catalog-list");
    try {
      const result = await request(config.labware_api_base + "/catalog");
      const select = templateForm.elements.template_code;
      select.replaceChildren(new Option("Choose an exact template", ""));
      result.templates.forEach(item => {
        const code = coordinates(item); select.add(new Option(item.name + " · " + code, code));
        const card = document.createElement("article"); card.dataset.search = (item.name + " " + code).toLowerCase();
        card.append(text("strong", item.name), text("p", code), objectLink(item.euid)); list.append(card);
      });
      select.disabled = false; templateForm.querySelector("button").disabled = false;
      status.textContent = result.templates.length + " persisted active templates in this deployment";
      document.getElementById("catalog-filter").addEventListener("input", event => {
        const filter = event.target.value.trim().toLowerCase(); [...list.children].forEach(card => { card.hidden = !card.dataset.search.includes(filter); });
      });
    } catch (error) { status.textContent = error.message; status.className = "labware-error"; }
  }
  catalog();
})();
