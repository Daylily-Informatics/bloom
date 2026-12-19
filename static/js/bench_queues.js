/* A queue assignment plans one bench item. A claim separately reserves its portion. */
"use strict";

window.BloomBenchQueues = function ({
  config, request, reads, byId, text, message, objectLink, field, input, choices, button, describe,
  openForm, showError, filters, status, workStages, platforms, clearSelection
}) {
  const filter = filters.elements.queue_euid;
  const publish = byId("bench-publish-queue"), retire = byId("bench-retire-queue");
  const origins = {plan: "Plan", research: "Research", deviation: "Deviation", atlas_receiving: "Atlas receiving",
    atlas_verification: "Atlas verification", bench_disposition: "Bench disposition"};
  const outcomes = {pass: "Pass", fail: "Fail", unseen: "No decision", ambiguous: "Ambiguous"};
  const labels = {select: "Select", reassign: "Reassign", withdraw: "Withdraw"};
  const caption = q => q.name + " · " + q.queue_euid;
  const criteria = q => [workStages[q.stage], platforms[q.platform], origins[q.origin], outcomes[q.qc_state]]
    .filter(Boolean).join(" · ");

  function options(catalog, previous) {
    byId("bench-queue-filter").hidden = !catalog;
    if (publish) publish.hidden = !catalog;
    filter.replaceChildren(new Option("All work", ""));
    for (const q of catalog?.queues || []) filter.add(new Option(caption(q), q.queue_euid));
    const retired = previous && !Array.from(filter.options).some(opt => opt.value === previous);
    if (retired) filter.add(new Option("Retired · " + previous, previous));
    filter.value = previous;
    if (retire) retire.hidden = !catalog || !previous || retired;
  }

  publish?.addEventListener("click", () => {
    const stage = filters.elements.stage.value;
    const name = input("name", "Queue name");
    name.maxLength = 120;
    const origin = choices("origin", {"": "Any origin", ...origins});
    const platform = choices("platform", {"": "Any platform", ...platforms});
    const qc = choices("qc_state", {"": "Any recorded state", ...outcomes});
    const nodes = [field("Name", name), field("Work origin", origin)];
    if (stage === "library_prep") nodes.push(field("Platform", platform), message("Only passing sources qualify."));
    else nodes.push(field("Quant decision", qc));
    nodes.push(message("These criteria define one revision. Publish a new queue to change them."));
    openForm("New queue · " + workStages[stage], nodes, "Publish queue", save =>
      save("queues", "Publish bench queue", {name: name.value.trim(), stage,
        origin: origin.value || null, platform: platform.value || null, qc_state: qc.value || null}));
  });

  retire?.addEventListener("click", () => {
    const queue_euid = filter.value, reason = input("reason");
    openForm("Retire " + filter.selectedOptions[0].text, [
      message("Existing selections keep their history. Reassign ready work before claiming it."),
      field("Reason", reason)
    ], "Retire queue", save => save("queue-retirements", "Retire bench queue", {queue_euid, reason: reason.value.trim()}));
  });

  function review(item, view) {
    const panel = text("div", "", "bench-queue-review");
    panel.append(text("strong", view.assignment ? "Selected · " + view.assignment.name : "No queue selected"),
      message(criteria(view.facts)), message("Work status · " + view.state));
    if (view.claimed_by) panel.append(message("Work claimed by " + view.claimed_by));
    if (view.reservation) panel.append(message("Portion reserved by " + view.reservation.assigned_to));
    for (const reason of view.blocked_reasons) panel.append(text("p", reason));
    panel.append(text("strong", "Eligible queues · " + view.eligible.length));
    for (const q of view.eligible) {
      panel.append(objectLink(q.queue_euid, caption(q)), message(criteria(q)));
    }
    if (view.history.length) {
      const details = document.createElement("details"), history = document.createElement("ol");
      details.append(text("summary", "Decision history · " + view.history.length), history);
      for (const event of view.history) {
        const row = text("li", "");
        row.append(objectLink(event.receipt_euid, labels[event.action] + " · " + event.name),
          message(event.actor + " · " + new Date(event.recorded_at).toLocaleString()),
          text("span", event.reason), message(criteria(event.facts) + " · " + event.rule_revision));
        if (event.workflow_task_id) row.append(message("Task · " + event.workflow_task_id));
        history.append(row);
      }
      panel.append(details);
    }
    const nodes = [describe(item), panel];
    const destinations = choices("queue", {"": "Choose a queue"});
    for (const q of view.eligible) destinations.add(new Option(caption(q), q.queue_euid));
    const withdraw = input("withdraw", "", false);
    withdraw.type = "checkbox";
    if (config.can_write && view.state === "ready" && (view.assignment || view.eligible.length)) {
      const reason = input("reason", "Explain the decision");
      reason.maxLength = 500;
      const task = input("workflow_task_id", "Exact Ekman task ID", false);
      const existingTask = view.assignment && view.history.at(-1)?.workflow_task_id;
      const destination = field(view.assignment ? "Reassign to" : "Select for", destinations);
      destinations.required = true;
      if (view.eligible.length) nodes.push(destination);
      if (view.assignment) {
        nodes.push(field("Withdraw selection", withdraw));
        withdraw.addEventListener("change", () => {
          destination.hidden = destinations.disabled = withdraw.checked;
          task.disabled = withdraw.checked;
        });
        if (!view.eligible.length) {
          withdraw.checked = withdraw.disabled = true;
          destinations.disabled = true;
        }
      }
      if (existingTask) nodes.push(message("Task · " + existingTask));
      else if (item.fulfillment?.state === "adopted" && view.eligible.length) nodes.push(field("Ekman task (optional)", task));
      nodes.push(field("Reason", reason), message("A selection does not claim the work or reserve material."));
      openForm("Queue decision", nodes, "Record decision", async save => {
        const action = withdraw.checked ? "withdraw" : view.assignment ? "reassign" : "select";
        const result = await save("queue-assignments", "Record bench queue selection", {
          item_euid: view.item_euid, expected_event_euid: view.last_event_euid, reason: reason.value.trim(), action,
          ...(!withdraw.checked ? {queue_euid: destinations.value} : {}),
          ...(!withdraw.checked && task.value.trim() ? {workflow_task_id: task.value.trim()} : {})
        });
        clearSelection();
        return result;
      });
    } else openForm("Queue details", nodes, "", null);
  }

  function show(item, state, actions) {
    state.append(message(item.queue_assignment ? "Queue · " + item.queue_assignment.name :
      item.queue_managed ? "Withdrawn · select a queue to resume" : "No queue selected"));
    const details = button("Queues", async () => {
      details.disabled = true;
      try {
        const view = await request(reads + "/items/" + encodeURIComponent(item.euid) + "/queues");
        if (details.isConnected && !byId("bench-dialog").open) review(item, view);
      } catch (error) { showError(status, error); }
      finally { details.disabled = false; }
    });
    actions.append(details);
  }
  return {options, show, canClaim: item => !item.queue_managed || Boolean(item.queue_assignment)};
};
