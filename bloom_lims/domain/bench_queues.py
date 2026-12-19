"""Physical worklist decisions. The item lock serializes selection with bench claims."""

from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.revisions import RevisionConflict, lock_records
from sqlalchemy import exists, select
from sqlalchemy.orm import aliased

from bloom_lims.domain import bench_allocation as allocation
from bloom_lims.domain import bench_batches as batches
from bloom_lims.domain import bench_fulfillment as fulfillment
from bloom_lims.domain import bench_sources as sources
from bloom_lims.domain.labware import RECEIPT_TEMPLATE, properties
from bloom_lims.domain.workflow_evidence import bloom_reference

PUBLISH = "publish_bench_queue"
RETIRE = "retire_bench_queue"
SELECT = "select_bench_queue"
METHODS = {PUBLISH, RETIRE, SELECT}
RETIRED = "retires_bench_queue"
DECISION = "bench_queue_decision_for"
DESTINATION = "bench_queue_destination"
PREVIOUS = "bench_queue_replaces"
FIELDS = ("stage", "platform", "origin", "qc_state")
BINDING_KEYS = (
    "workflow_plan",
    "atlas_test_tenant_id",
    "atlas_test_euid",
    "signed_review_publication_euid",
)


def _definition(service, euid, *, writing=False):
    receipt = batches._receipt(service, euid, PUBLISH)
    if writing:
        lock_records(service.session, [receipt])
    if service._lineages_to_child(receipt, RETIRED):
        raise RevisionConflict("This queue has been retired. Choose a current queue.")
    return receipt


def _result(receipt):
    return properties(receipt)["result"]


def _head(service, item):
    edge = fulfillment.single_edge(fulfillment.incoming_active(service, item, DECISION))
    if edge is None and properties(item).get("queue_sequence"):
        raise RevisionConflict("This work item needs its queue history reconciled")
    return edge


def _selection(edge):
    if edge is not None:
        record = _result(edge.parent_instance)
        if record["action"] != "withdraw":
            return record
    return None


def selected_for(service, queue_euid):
    """Filter members by current lineage before cursor and limit are applied."""
    queue = batches._receipt(service, queue_euid, PUBLISH)
    choice = generic_instance_lineage
    destination = aliased(generic_instance_lineage)
    return (
        select(choice.child_instance_uid)
        .join(
            destination, destination.parent_instance_uid == choice.parent_instance_uid
        )
        .where(
            *batches._scoped(service, choice),
            *batches._scoped(service, destination),
            choice.relationship_type == DECISION,
            choice.json_addl["properties"]["labware"]["state"].as_string() == "active",
            destination.relationship_type == DESTINATION,
            destination.child_instance_uid == queue.uid,
        )
    )


def _matches(definition, facts):
    return all(definition[k] is None or definition[k] == facts[k] for k in FIELDS)


def _facts(service, item, row):
    return {
        **{key: row[key] for key in FIELDS},
        "source_material_euid": row["source_material_euid"],
        "source_location": service._location_token(row["source_location"]),
        "qc_decision_euid": row["qc_decision_euid"],
        "signed_review_publication_euid": row["signed_review_publication_euid"],
        "selection_revision": row["selection_revision"],
        "source_role": row["fulfillment_source_role"],
    }


def _rosters(service, item):
    summaries, observations = [], []
    for link in service._lineages_to_child(item, batches.ROSTER):
        batch = service.batch(link.parent_instance.euid)
        member = next(m for m in batch["members"] if m["item_euid"] == item.euid)
        summaries.append(
            {
                "batch_euid": batch["batch_euid"],
                "roster_count": batch["roster_count"],
                "processed_count": batch["processed_count"],
                "status": member["status"],
                "latest_event_euid": member["latest_event_euid"],
            }
        )
        observations.extend(
            e
            for e in member["history"]
            if e["event_euid"] == member["latest_event_euid"]
        )
    return summaries, observations


def _member_statuses(service, item):
    """Selection and claim need only this member's observations, never peers."""
    for link in service._lineages_to_child(item, batches.ROSTER):
        member = batches._member_state({"item_euid": item.euid})
        events = batches._events(service, link.parent_instance, item)
        batches._project_history({item.euid: member}, events)
        yield member


def _blockers(service, item, row, rosters):
    reasons = []
    if row["state"] not in {"ready", "claimed"}:
        reasons.append("The work item is " + row["state"])
    if row["origin"] == "atlas_verification" and (
        not row["fulfillment"] or row["fulfillment"]["state"] != "adopted"
    ):
        reasons.append("The Test has not adopted the verified pick")
    if row["reservation"] and row["reservation"]["item_euid"] != item.euid:
        reasons.append("Another operation holds this material portion")
    if any(r["status"] == "held" for r in rosters):
        reasons.append("A batch observation places this member on hold")
    if row["stage"] == "library_prep":
        if row["qc_state"] != "pass":
            reasons.append("The source needs a passing quant decision")
        group = fulfillment.group_for(service, item)
        if group is not None:
            try:
                sources.eligible_for_library(
                    service, group, service._source(item), row["platform"]
                )
            except (ValueError, RevisionConflict) as exc:
                reasons.append(str(exc))
    return reasons


def _review(service, item, current, row, definitions, rosters):
    facts = _facts(service, item, row)
    blocked = _blockers(service, item, row, rosters)
    eligible = [] if blocked else [q for q in definitions if _matches(q, facts)]
    if current:
        if current["facts"] != facts:
            blocked.append(
                "Evidence changed after selection. Review and reassign the work."
            )
        if current.get("workflow_task_id"):
            binding = batches._binding(service, item, record=False)
            if binding["binding_status"] != "adopted" or any(
                current[key] != binding[key] for key in BINDING_KEYS
            ):
                blocked.append(
                    "The signed Test or Plan changed. Withdraw this task selection."
                )
        if not any(q["queue_euid"] == current["queue_euid"] for q in definitions):
            blocked.append("The selected queue was retired")
    return facts, eligible, blocked


def _public_choice(choice):
    if choice is None:
        return None
    return {
        k: choice[k]
        for k in (
            "receipt_euid",
            "queue_euid",
            "name",
            "rule_revision",
            "actor",
            "recorded_at",
        )
    }


def assignment_summary(service, item):
    if not properties(item).get("queue_sequence"):
        return None
    return _public_choice(_selection(_head(service, item)))


def check_claim(service, item, request):
    """A direct individual claim is distinct from taking queue-managed work."""
    expected = request.get("queue_assignment_euid")
    if not properties(item).get("queue_sequence") and expected is None:
        if any(m["status"] == "held" for m in _member_statuses(service, item)):
            raise RevisionConflict("A batch observation places this member on hold")
        return
    head = _head(service, item)
    current = _selection(head)
    if not current or current["receipt_euid"] != expected:
        raise RevisionConflict(
            "Select the current queue assignment before claiming this work"
        )
    queue = _definition(service, current["queue_euid"], writing=True)
    row = service._row(item)
    _, eligible, blockers = _review(
        service, item, current, row, [_result(queue)], _member_statuses(service, item)
    )
    if blockers or not eligible:
        raise RevisionConflict(
            " ".join(blockers) or "The selected queue no longer accepts this work"
        )
    service._edge(service.receipt, head.parent_instance, "claims_queue_selection")


class BenchQueues:
    def queue_definitions(self, stage=None):
        obj = generic_instance
        retired = generic_instance_lineage
        p = obj.json_addl["properties"]
        statement = select(obj).where(
            *batches._scoped(self, obj),
            obj.template_uid == self.template(RECEIPT_TEMPLATE).uid,
            p["state"].as_string() == "complete",
            p["command"]["method"].as_string() == PUBLISH,
            ~exists(
                select(1).where(
                    *batches._scoped(self, retired),
                    retired.relationship_type == RETIRED,
                    retired.child_instance_uid == obj.uid,
                )
            ),
        )
        if stage:
            statement = statement.where(p["result"]["stage"].as_string() == stage)
        return [
            {
                k: _result(receipt)[k]
                for k in ("name", "queue_euid", "rule_revision", *FIELDS)
            }
            for receipt in self.session.scalars(
                statement.order_by(p["result"]["name"].as_string(), obj.euid)
            )
        ]

    def publish_bench_queue(self, request):
        # The immutable publication receipt itself identifies this set of criteria.
        return {
            **request,
            "queue_euid": self.receipt.euid,
            "rule_revision": self.receipt.euid,
            "actor": self.email,
        }

    def retire_bench_queue(self, request):
        definition = _definition(self, request["queue_euid"], writing=True)
        self._edge(self.receipt, definition, RETIRED)
        # Touch the locked row, leaving the original command and result immutable.
        # A concurrent selector must see the retirement or get a serialization conflict.
        allocation.update_state(self, definition, queue_retired=True)
        return {**request, "actor": self.email}

    def select_bench_queue(self, request):
        item = self._item(request["item_euid"])
        lock_records(self.session, [item])
        old = _head(self, item)
        prior = _selection(old)
        last_id = old.parent_instance.euid if old else None
        if request["expected_event_euid"] != last_id:
            raise RevisionConflict(
                "The selection changed. Open the work item for its current assignment."
            )
        action = request["action"]
        if (action == "select") != (prior is None):
            raise RevisionConflict(
                "Use select for unassigned work and reassign or withdraw for queued work"
            )
        if properties(item)["state"] != "ready":
            raise RevisionConflict(
                "Only ready work can change queues. Reconcile any active claim first."
            )
        row = self._row(item)
        if action == "withdraw":
            definition = prior
            facts = _facts(self, item, row)
        else:
            target = _definition(self, request["queue_euid"], writing=True)
            definition = _result(target)
            facts, eligible, blocked = _review(
                self, item, None, row, [definition], _member_statuses(self, item)
            )
            if blocked or not eligible:
                raise RevisionConflict(
                    " ".join(blocked) or "This work does not meet the queue criteria"
                )
            self._edge(self.receipt, target, DESTINATION)
        binding = batches._binding(self, item)
        task = request.get("workflow_task_id")
        if task and binding["binding_status"] != "adopted":
            raise ValueError(
                "An Ekman task requires the signed Test and its adopted Plan"
            )
        if prior and prior.get("workflow_task_id"):
            if task and task != prior["workflow_task_id"]:
                raise RevisionConflict(
                    "Withdraw the existing task assignment before changing its task"
                )
            if any(prior[k] != binding[k] for k in BINDING_KEYS):
                if action != "withdraw" or task:
                    raise RevisionConflict(
                        "The Test or Plan changed. Withdraw the prior selection first."
                    )
            else:
                task = prior["workflow_task_id"]
        batches._observed_task(self, task)
        self._edge(self.receipt, self._source(item), "bench_queue_source")
        if facts["qc_decision_euid"]:
            self._edge(
                self.receipt, self._require(facts["qc_decision_euid"]), "bench_queue_qc"
            )
        new = self._edge(self.receipt, item, DECISION)
        if old:
            self._edge(self.receipt, old.parent_instance, PREVIOUS)
            self._close_placement(old, new)
        sequence = properties(item).get("queue_sequence", 0) + 1
        allocation.update_state(self, item, queue_sequence=sequence)
        return {
            **binding,
            "workflow_task_id": task,
            "sequence": sequence,
            "action": action,
            "receipt_euid": self.receipt.euid,
            "item_euid": item.euid,
            "queue_euid": definition["queue_euid"],
            "name": definition["name"],
            "rule_revision": definition["rule_revision"],
            "facts": facts,
            "actor": self.email,
            "principal": self.bench_actor_id,
            "reason": request["reason"],
            "recorded_at": self.receipt.created_dt.isoformat(),
        }

    def item_queues(self, item_euid):
        item = self._item(item_euid)
        view, _, _ = self._queue_view(item)
        return view

    def _queue_view(self, item):
        row = self._row(item)
        changes = self._lineages_to_child(item, DECISION)
        decisions = sorted(
            (_result(edge.parent_instance) for edge in changes),
            key=lambda record: record["sequence"],
        )
        current = _selection(_head(self, item))
        rosters, observations = _rosters(self, item)
        facts, eligible, reasons = _review(
            self, item, current, row, self.queue_definitions(row["stage"]), rosters
        )
        history = [
            {
                **_public_choice(d),
                "action": d["action"],
                "reason": d["reason"],
                "workflow_task_id": d["workflow_task_id"],
                "facts": d["facts"],
            }
            for d in decisions
        ]
        return (
            {
                "item_euid": item.euid,
                "state": row["state"],
                "facts": facts,
                "eligible": eligible,
                "assignment": _public_choice(current),
                "last_event_euid": decisions[-1]["receipt_euid"] if decisions else None,
                "blocked_reasons": reasons,
                "claimed_by": row["assigned_to"] if row["state"] == "claimed" else None,
                "reservation": row["reservation"],
                "batches": rosters,
                "history": history,
            },
            decisions,
            observations,
        )

    def queue_status(self, item_euid, workflow_task_id):
        """Project only this signed item and a task previously recorded by the owner."""
        item = self._item(item_euid)
        binding = batches._binding(self, item, record=False)
        if binding["binding_status"] != "adopted":
            raise LookupError("This bench item has no signed Test and adopted Plan")
        view, decisions, observations = self._queue_view(item)

        def bound(event):
            return (
                event.get("workflow_task_id") == workflow_task_id
                and event.get("binding_status") == "adopted"
                and all(event[k] == binding[k] for k in BINDING_KEYS)
            )

        if decisions:
            proof = decisions[-1] if bound(decisions[-1]) else None
        else:
            proof = next((e for e in observations if bound(e)), None)
        if not proof:
            raise LookupError(
                "This item has no current owner evidence for the requested task"
            )
        reservation = view["reservation"]
        own = reservation and reservation["item_euid"] == item.euid
        queue = {
            "state": view["state"],
            "assignment": view["assignment"],
            "eligible": [
                {k: q[k] for k in ("queue_euid", "name", "rule_revision")}
                for q in view["eligible"]
            ],
            "blocked_reasons": view["blocked_reasons"],
            "claimed_by": view["claimed_by"],
            "reservation": {
                k: reservation[k]
                for k in ("allocation_euid", "item_euid", "assigned_to")
            }
            if own
            else None,
            "batches": [
                r
                for r in view["batches"]
                if any(
                    e["event_euid"] == r["latest_event_euid"] and bound(e)
                    for e in observations
                )
            ],
            "history": [
                {
                    k: d[k]
                    for k in (
                        "receipt_euid",
                        "action",
                        "queue_euid",
                        "name",
                        "actor",
                        "reason",
                        "recorded_at",
                    )
                }
                for d in decisions
                if bound(d)
            ],
        }
        return {
            **{k: binding[k] for k in ("binding_status", *BINDING_KEYS[:3])},
            "member": bloom_reference(item, "bench-item", item.record_revision),
            "workflow_task_id": proof["workflow_task_id"],
            "item_euid": item.euid,
            "stage": properties(item)["stage"],
            "queue": queue,
        }
