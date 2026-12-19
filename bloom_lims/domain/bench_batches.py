"""Trace physical batches through immutable lab-action receipts and native lineage."""

from datetime import datetime, timezone

from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.revisions import RevisionConflict, lock_records
from sqlalchemy import exists, select
from sqlalchemy.orm import aliased

from bloom_lims.domain import bench_allocation as allocation
from bloom_lims.domain import bench_fulfillment as fulfillment
from bloom_lims.domain import bench_scans
from bloom_lims.domain.labware import RECEIPT_TEMPLATE, identity, properties
from bloom_lims.domain.workflow_evidence import bloom_reference

OPEN = "open_bench_batch"
EVENT = "record_batch_event"
METHODS = {OPEN, EVENT, bench_scans.SCAN}
ROSTER = "bench_batch_roster"
EVENTS = "bench_batch_event"
MEMBER = "bench_event_item"
COMPLETION = "bench_event_completion"
CORRECTED = "bench_event_superseded_by"


def _utc(when):
    return when.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _receipt(service, euid, method):
    obj = service._require(euid)
    data = properties(obj)
    if (
        identity(obj)["template_code"] != RECEIPT_TEMPLATE
        or data.get("state") != "complete"
        or data.get("command", {}).get("method") != method
    ):
        raise ValueError(f"Select a completed {method} receipt")
    return obj


def _active(service, obj):
    return not service._lineages_from_parent(obj, CORRECTED)


def _edge(service, parent, relation, child):
    edges = service._lineages_to_child(child, relation)
    return any(edge.parent_instance_uid == parent.uid for edge in edges)


def _link_correction(service, batch, item, previous):
    old = _receipt(service, previous, EVENT)
    if not _edge(service, batch, EVENTS, old) or not _edge(service, old, MEMBER, item):
        raise ValueError("A correction must identify this batch and this exact member")
    if not _active(service, old):
        raise RevisionConflict("This event was already corrected. Select its successor")
    service._edge(old, service.receipt, CORRECTED)
    return old


def _completed_operation(service, item, euid, previous):
    from bloom_lims.domain.bench import COMPLETION as FINISHED_BY

    link = fulfillment.single_edge(service._lineages_from_parent(item, FINISHED_BY))
    if (
        not link
        or properties(item)["state"] != "completed"
        or link.child_instance.euid != euid
        or properties(link.child_instance).get("state") != "complete"
    ):
        raise ValueError("Use this member's recorded completion receipt")
    receipt = link.child_instance
    lock_records(service.session, [receipt])
    for edge in service._lineages_to_child(receipt, COMPLETION):
        if previous is not None and edge.parent_instance_uid == previous.uid:
            continue
        if _active(service, edge.parent_instance):
            raise RevisionConflict("This completion already belongs to a batch event")
    return receipt


def _scoped(service, model):
    return (*service._scope(model), model.is_deleted.is_(False))


def _test_members(service, tenant, test):
    if (test is None) != (tenant is None):
        raise ValueError("Supply both the Atlas Test and its tenant")
    if test is None:
        return None
    context = fulfillment.find(service, fulfillment.test_key(tenant, test))
    edge = generic_instance_lineage
    return select(edge.child_instance_uid).where(
        *_scoped(service, edge),
        edge.relationship_type == fulfillment.TEST_ITEMS,
        edge.parent_instance_uid == context.uid if context else False,
    )


def _roster_filter(service, batch, members):
    link = aliased(generic_instance_lineage)
    return exists(
        select(1).where(
            *_scoped(service, link),
            link.relationship_type == ROSTER,
            link.parent_instance_uid == batch.uid,
            link.child_instance_uid.in_(members),
        )
    )


def _event_filter(service, batch, members, operator, since, until, processed_only):
    observation = aliased(generic_instance)
    event, superseded = (aliased(generic_instance_lineage) for _ in range(2))
    result = observation.json_addl["properties"]["result"]
    conditions = [
        *_scoped(service, observation),
        *_scoped(service, event),
        event.parent_instance_uid == batch.uid,
        event.relationship_type == EVENTS,
        event.child_instance_uid == observation.uid,
        ~exists(
            select(1).where(
                *_scoped(service, superseded),
                superseded.parent_instance_uid == observation.uid,
                superseded.relationship_type == CORRECTED,
            )
        ),
    ]
    if since:
        conditions.append(result["observed_at"].as_string() >= _utc(since))
    if until:
        conditions.append(result["observed_at"].as_string() < _utc(until))
    if operator:
        conditions.append(result["operator"].as_string() == operator)
    if processed_only:
        conditions.append(result["observation"].as_string() == "processed")
    if members is not None:
        member = aliased(generic_instance_lineage)
        conditions.extend(
            [
                *_scoped(service, member),
                member.parent_instance_uid == observation.uid,
                member.relationship_type == MEMBER,
                member.child_instance_uid.in_(members),
            ]
        )
    return exists(select(1).where(*conditions))


def _summary(receipt):
    result = properties(receipt)["result"]
    return {
        "batch_euid": receipt.euid,
        "stage": result["stage"],
        "station": result["station"],
        "operator": result["operator"],
        "recorded_at": result["recorded_at"],
        "roster_count": len(result["members"]),
    }


def _binding(service, item, *, record=True):
    """Capture only the Test signed for this member and the Plan adopted at observation time."""
    binding = {
        "binding_status": "unbound",
        "workflow_plan": None,
        "atlas_test_tenant_id": None,
        "atlas_test_euid": None,
        "atlas_review_tenant_id": None,
        "atlas_commercial_signed_review_euid": None,
        "signed_review_publication_euid": None,
    }
    try:
        context = fulfillment.context_for(service, item)
        review = fulfillment.signed_review(service, item)
        if context is None or review is None:
            return binding
        test = properties(context)
        evidence = properties(review)
        signed = evidence["command"]["request"]
        if evidence["state"] != "complete" or any(
            not signed.get(field) or signed[field] != test.get(field)
            for field in ("atlas_test_tenant_id", "atlas_test_euid")
        ):
            return {**binding, "binding_status": "mismatch"}
        plan = fulfillment.adopted_workflow(service, context)
    except RevisionConflict:
        return {**binding, "binding_status": "ambiguous"}
    if record:
        service._edge(service.receipt, review, "bench_observation_signed_review")
        service._edge(service.receipt, context, "bench_observation_fulfillment")
    binding.update(
        binding_status="signed",
        atlas_test_tenant_id=signed["atlas_test_tenant_id"],
        atlas_test_euid=signed["atlas_test_euid"],
        atlas_review_tenant_id=signed["atlas_review_tenant_id"],
        atlas_commercial_signed_review_euid=signed[
            "atlas_commercial_signed_review_euid"
        ],
        signed_review_publication_euid=review.euid,
    )
    if plan:
        if test["state"] == "adopted" and plan["euid"] == test.get(
            "plan_id"
        ) == properties(item).get("plan_id"):
            binding.update(binding_status="adopted", workflow_plan=plan)
        else:
            binding["binding_status"] = "mismatch"
    return binding


def _observed_task(service, task_id):
    """Keep the operator's observation. Ekman resolves its own live occurrence."""
    if task_id is None:
        return
    service.attach_identifier_reference(
        {
            "source_euid": service.receipt.euid,
            "namespace": "ekman",
            "kind": "bpmn-task",
            "value": task_id,
            "canonical_uri": None,
            "relationship_type": "observed_bench_task",
            "assertion_authority": "bloom.bench/v1",
            "source_evidence": service.operation_id,
        }
    )


def _event_view(receipt):
    return {
        **properties(receipt)["result"],
        "observation_receipt": bloom_reference(
            receipt, "bench-observation", receipt.record_revision
        ),
    }


def _events(service, batch, item=None):
    event = generic_instance
    edge = generic_instance_lineage
    query = (
        select(event)
        .join(edge, edge.child_instance_uid == event.uid)
        .where(
            *_scoped(service, event),
            *_scoped(service, edge),
            edge.parent_instance_uid == batch.uid,
            edge.relationship_type == EVENTS,
        )
    )
    if item is not None:
        member = aliased(generic_instance_lineage)
        query = query.join(member, member.parent_instance_uid == event.uid).where(
            *_scoped(service, member),
            member.relationship_type == MEMBER,
            member.child_instance_uid == item.uid,
        )
    return service.session.scalars(query.order_by(event.created_dt, event.uid)).all()


def _member_state(row):
    return {
        **row,
        "history": [],
        "processed": False,
        "status": "planned",
        "latest_event_euid": None,
    }


def _project_history(members, rows):
    results = [_event_view(row) for row in rows]
    corrections = {
        event["supersedes_event_euid"]: event["event_euid"]
        for event in results
        if event["supersedes_event_euid"]
    }
    # Histories stay in recording order. Current status follows the observed
    # time even when an operator records an earlier observation retrospectively.
    latest = {}
    for event in results:
        key = event["item_euid"]
        member = members[key]
        event["corrected_by"] = corrections.get(event["event_euid"])
        member["history"].append(event)
        if event["corrected_by"]:
            continue
        if event["observation"] == "processed":
            member["processed"] = True
        if key not in latest or event["observed_at"] >= latest[key]:
            latest[key] = event["observed_at"]
            member.update(
                status=event["observation"], latest_event_euid=event["event_euid"]
            )
    for member in members.values():
        for event in member["history"]:
            event.update(
                member_status=member["status"],
                latest_event_euid=member["latest_event_euid"],
            )


class BenchBatches:
    def batch_scan(self, request):
        return bench_scans.resolve(self, request)

    def record_batch_scan(self, request):
        return {
            **bench_scans.resolve(self, request, record=True),
            "scan_receipt_euid": self.receipt.euid,
            "observed_at": _utc(datetime.fromisoformat(request["observed_at"])),
            "operator": self.email,
            "principal": self.bench_actor_id,
            "recorded_at": self.receipt.created_dt.isoformat(),
        }

    def open_bench_batch(self, request):
        from bloom_lims.domain import bench_queues

        members = []
        scans = {}
        roster = [self._item(euid) for euid in request["item_euids"]]
        lock_records(self.session, roster)
        expected = request.get("expected_assignments", {})
        for item in roster:
            euid = item.euid
            values = properties(item)
            if values["stage"] != request["stage"]:
                raise ValueError("Select bench items from one stage")
            # Manual rosters and retrospective scans attest membership only.
            selected = None
            if euid in expected:
                selected = bench_queues.assignment_summary(self, item)
                if expected[euid] != (selected["receipt_euid"] if selected else None):
                    raise RevisionConflict(
                        "The queue assignment changed. Review the item and add it to the roster again."
                    )
            source = self._source(item)
            location = self._location(source)
            context = fulfillment.context_for(self, item)
            scan_euid = request.get("scan_receipts", {}).get(euid)
            scan = None
            if scan_euid:
                if scan_euid not in scans:
                    saved = _receipt(self, scan_euid, bench_scans.SCAN)
                    scans[scan_euid] = saved
                    self._edge(self.receipt, saved, bench_scans.ROSTER_SCAN)
                scan = bench_scans.attribution(
                    scans[scan_euid], item.euid, source, location
                )
            membership = self._edge(
                self.receipt, item, ROSTER, scan_receipt_euid=scan_euid
            )
            if selected:
                self._edge(
                    self.receipt,
                    self._require(selected["receipt_euid"]),
                    "bench_roster_selection",
                )
            members.append(
                {
                    "item_euid": item.euid,
                    "queue_assignment": selected,
                    "membership_edge_euid": membership.euid,
                    "source_material_euid": source.euid,
                    "source_location": location,
                    "scan": scan,
                    "status": "planned",
                    "platform": values.get("platform"),
                    "fulfillment": fulfillment.context_row(context)
                    if context
                    else None,
                }
            )
        return {
            "batch_euid": self.receipt.euid,
            "stage": request["stage"],
            "station": request["station"],
            "operator": self.email,
            "principal": self.bench_actor_id,
            "recorded_at": self.receipt.created_dt.isoformat(),
            "members": members,
        }

    def record_batch_event(self, request):
        batch = _receipt(self, request["batch_euid"], OPEN)
        item = self._item(request["item_euid"])
        lock_records(self.session, [item])
        if not _edge(self, batch, ROSTER, item):
            raise ValueError("This item is outside the recorded roster")
        previous = None
        if request["supersedes_event_euid"]:
            previous = _link_correction(
                self, batch, item, request["supersedes_event_euid"]
            )
        completion = None
        if request["observation"] == "processed":
            receipt = _completed_operation(
                self, item, request["completion_receipt_euid"], previous
            )
            self._edge(self.receipt, receipt, COMPLETION)
            source = properties(item)
            completion = {
                "operation_key": properties(receipt)["operation_id"],
                "recorded_at": receipt.created_dt.isoformat(),
                "assigned_to": source.get("assigned_to"),
                "assigned_principal": source.get("assigned_principal"),
                "claimed_location": source.get("claimed_location"),
            }
        scan = None
        if request.get("scan_receipt_euid"):
            saved = _receipt(self, request["scan_receipt_euid"], bench_scans.SCAN)
            self._edge(self.receipt, saved, bench_scans.OBSERVATION_SCAN)
            source = self._source(item)
            scan = bench_scans.attribution(
                saved, item.euid, source, self._location(source)
            )
            identifier = scan["scanned_euid"] or scan["scanned_identifier"]["value"]
            if identifier != request["observed_identifier"]:
                scan["status"] = "mismatch"
        self._edge(batch, self.receipt, EVENTS)
        self._edge(self.receipt, item, MEMBER)
        _observed_task(self, request.get("workflow_task_id"))
        # Publish a new item revision so a waiting claimant cannot use a
        # pre-observation REPEATABLE READ snapshot after a hold or correction.
        allocation.update_state(
            self,
            item,
            observation_sequence=properties(item).get("observation_sequence", 0) + 1,
        )
        return {
            **request,
            **_binding(self, item),
            "batch": bloom_reference(batch, "bench-batch", batch.record_revision),
            "bench_item": bloom_reference(item, "bench-item", item.record_revision),
            "stage": properties(item)["stage"],
            "scan": scan,
            "completion": completion,
            "event_euid": self.receipt.euid,
            "operator": self.email,
            "principal": self.bench_actor_id,
            "recorded_at": self.receipt.created_dt.isoformat(),
            "observed_at": _utc(datetime.fromisoformat(request["observed_at"])),
        }

    def batch_event(self, euid):
        event = _receipt(self, euid, EVENT)
        batch = fulfillment.parent(self, event, EVENTS)
        link = fulfillment.single_edge(self._lineages_from_parent(event, MEMBER))
        if batch is None or link is None:
            raise LookupError("This observation has no linked batch member")
        item = link.child_instance
        member = _member_state({"item_euid": item.euid})
        _project_history({item.euid: member}, _events(self, batch, item))
        for entry in member["history"]:
            if entry["event_euid"] == event.euid:
                return entry
        raise LookupError("This observation is outside the linked batch")

    def batch(self, euid):
        batch = _receipt(self, euid, OPEN)
        # The roster snapshot records holders at selection. A later placement,
        # claim, or completion elsewhere cannot silently rewrite this batch.
        roster = properties(batch)["result"]["members"]
        members = {row["item_euid"]: _member_state(row) for row in roster}
        _project_history(members, _events(self, batch))
        return {
            **_summary(batch),
            "members": list(members.values()),
            "processed_count": sum(row["processed"] for row in members.values()),
        }

    def batches(
        self,
        *,
        stage,
        station,
        operator,
        since,
        until,
        test_tenant,
        test,
        processed_only,
        cursor,
        limit,
    ):
        if since and until and since >= until:
            raise ValueError("Select a positive observation time window")
        members = _test_members(self, test_tenant, test)
        batch = generic_instance
        props = batch.json_addl["properties"]
        clauses = [
            *_scoped(self, batch),
            batch.template_uid == self.template(RECEIPT_TEMPLATE).uid,
            props["state"].as_string() == "complete",
            props["command"]["method"].as_string() == OPEN,
        ]
        if stage:
            clauses.append(props["result"]["stage"].as_string() == stage)
        if station:
            clauses.append(props["result"]["station"].as_string() == station)
        if operator or since or until or processed_only:
            clauses.append(
                _event_filter(
                    self, batch, members, operator, since, until, processed_only
                )
            )
        elif members is not None:
            clauses.append(_roster_filter(self, batch, members))
        if cursor:
            clauses.append(batch.euid > cursor)
        records = self.session.scalars(
            select(batch).where(*clauses).order_by(batch.euid).limit(limit + 1)
        ).all()
        return {
            "items": [_summary(row) for row in records[:limit]],
            "next_cursor": records[limit - 1].euid if len(records) > limit else None,
        }
