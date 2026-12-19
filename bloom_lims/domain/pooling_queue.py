"""Outstanding physical pooling requests, claims and their actual new contributions."""

from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records
from sqlalchemy import exists, or_, select

from bloom_lims.domain import bench_allocation as allocation
from bloom_lims.domain import forecast_scope as audience
from bloom_lims.domain.index_stock import scoped_key
from bloom_lims.domain.labware import HOLD, WORKSET_MEMBERSHIP, identity, properties
from bloom_lims.domain.library_pool import is_sequencing_pool, member, plate_for
from bloom_lims.domain.pool_policy import proposal_view, record
from bloom_lims.domain.supplemental_demand import authorize

REQUEST = "request_pooling"
LIBRARY = "requested_pool_library"
FULFILLED = "fulfilled_by_pool_composition"
PROPOSED = "considered_for_pool_proposal"
CLAIM = "pooling_work_claim"
RELEASE = "released_pooling_work_claim"


def create(service, request):
    library = service._require(request["library_euid"])
    work_scope = request.get("work_scope", audience.ORDINARY)
    pilot_id = request.get("pilot_workset_euid")
    workset = audience.selected_workset(service, work_scope, pilot_id)
    if (library.category, library.type, properties(library).get("platform")) != (
        "material",
        "library",
        request["platform"],
    ):
        raise ValueError(
            "The pooling request must identify a physical library on the chosen platform"
        )
    if workset:
        if service.workset is None or service.workset.uid != workset.uid:
            raise ValueError("The physical command must use the selected pilot workset")
        if properties(library).get(
            "operational_use"
        ) != "TESTING" or not audience.library_enrollment(service, library, workset):
            raise PermissionError(
                "The requested library must have an affirmative TESTING enrollment in this workset"
            )
    anchor = None
    if request["origin"] == "plan":
        anchor = service._require(request["bench_item_euid"])
        context = properties(anchor)
        completions = service._lineages_from_parent(anchor, "bench_finished_by_command")
        output = (
            properties(completions[0].child_instance).get("result", {})
            if len(completions) == 1
            else {}
        )
        if (
            identity(anchor)["template_code"] != "data/bench-work/item/2.1"
            or context.get("origin") != "plan"
            or context.get("stage") != "library_prep"
            or context.get("platform") != request["platform"]
            or context.get("plan_id") != request["plan_id"]
            or context.get("atlas_test_euid") != request["atlas_test_euid"]
            or (output.get("material") or {}).get("euid") != library.euid
        ):
            raise ValueError(
                "The accepted Plan library-preparation receipt must name this actual library and Test"
            )
        service._edge(service.receipt, anchor, "pooling_requested_for_bench_item")
        service._edge(
            service.receipt,
            completions[0].child_instance,
            "pooling_input_library_preparation",
        )
    authorization = authorize(service, request, library, anchor)
    for field, relation in (
        ("target_pool_euid", "requested_top_off_pool"),
        ("prior_pool_euid", "requested_repool_after"),
    ):
        if request.get(field):
            pool = service._require(request[field])
            audience.check_pool_audience(service, pool, workset)
            if (
                not is_sequencing_pool(pool)
                or properties(pool).get("platform") != request["platform"]
            ):
                raise ValueError(
                    "The named pool must belong to the same platform as the selected library"
                )
            if field == "prior_pool_euid":
                from bloom_lims.domain.pool_history import qualification

                _, previous = qualification(service, pool)
                if not any(
                    m["library_euid"] == library.euid for m in previous["members"]
                ):
                    raise ValueError(
                        "The previous pool needs a qualified membership containing the requested library"
                    )
            service._edge(service.receipt, pool, relation)
    if request.get("prior_run_euid"):
        run = service._require(request["prior_run_euid"])
        if (
            run.type != "sequencing-run"
            or properties(run).get("platform") != request["platform"]
        ):
            raise ValueError(
                "The previous sequencing run must match the library platform"
            )
        if workset and request["origin"] != "plan":
            raise PermissionError(
                "A measured pilot forecast must be submitted by the authenticated Plan integration"
            )
        source = audience.forecast_scope(
            service, library, run.euid, pilot_id, request.get("prior_carrier_euid")
        )
        if source["instrument_is_testing"] and not workset:
            if request["origin"] != "plan" or not any(
                row["plan_id"] == request.get("plan_id")
                and row["atlas_test_euid"] == request.get("atlas_test_euid")
                for row in source["library_plan_work"]
            ):
                raise PermissionError(
                    "A declared test-instrument acquisition requires its originating Test and Plan"
                )
        if not source["eligible"] or source["run_euid"] != run.euid:
            raise ValueError(
                "The preceding observed acquisition is ineligible for this queue: "
                + ", ".join(source["reasons"])
            )
        service._edge(
            service.receipt,
            service._require(source["observed_member_receipt_euid"]),
            "resequencing_observed_member",
        )
        if source["enrollment_receipt_euid"]:
            service._edge(
                service.receipt,
                service._require(source["enrollment_receipt_euid"]),
                "resequencing_workset_enrollment",
            )
        service._edge(service.receipt, run, "prior_run_for_resequencing")
        service._dewey_evidence(
            service.receipt,
            request["decision_evidence"],
            "resequencing_measured_decision"
            if authorization.get("evidence_kind") == "measured"
            else "resequencing_forecast_decision",
        )
    if service.workset:
        service._edge(service.workset, service.receipt, WORKSET_MEMBERSHIP)
    service._edge(service.receipt, library, LIBRARY)
    return {
        **request,
        **authorization,
        **audience.scope_fields(pilot_id),
        "demand_euid": service.receipt.euid,
        "requested_by": service.email,
        "requested_at": service.receipt.created_dt.isoformat(),
        "atlas_verification_euid": properties(anchor).get("atlas_verification_euid")
        if anchor
        else None,
    }


def load(service, euid):
    return record(service, euid, REQUEST)


def by_key(service, key, work_scope=audience.ORDINARY, pilot_workset_euid=None):
    operation = service.operation_receipt(scoped_key("pooling-demand", key))
    return row(
        service, operation["result"]["demand_euid"], work_scope, pilot_workset_euid
    )


def current_claim(service, demand):
    active = []
    for link in service._lineages_from_parent(demand, CLAIM):
        item = link.child_instance
        if not service._lineages_from_parent(item, RELEASE):
            active.append(item)
    if len(active) > 1:
        raise RevisionConflict("The pooling request has conflicting active claims")
    return active[0] if active else None


def fulfilled(service, demand):
    links = service._lineages_from_parent(demand, FULFILLED)
    if len(links) > 1:
        raise RevisionConflict(
            "The pooling request has conflicting completion receipts"
        )
    if not links:
        return None
    receipt = links[0].child_instance
    result = properties(receipt)["result"]
    return {
        **{
            k: result[k]
            for k in (
                "operation_receipt_euid",
                "pool_euid",
                "pool_revision",
                "proposal_euid",
                "decision_receipt_euid",
            )
        },
        "destination_tube_euid": result.get("destination_tube_euid")
        or result["source_tube_euid"],
        "kind": "new_draw"
        if result.get("basis") == "recorded_draw"
        else "new_contribution",
        "run_euid": result.get("run_euid"),
        "carrier_euid": result.get("carrier_euid"),
        "operation_key": result["operation_id"],
        "recorded_at": receipt.created_dt.isoformat(),
    }


def source_library(service, demand):
    source = service._lineages_from_parent(demand, LIBRARY)
    if len(source) != 1:
        raise ValueError(
            "The pooling request does not resolve to exactly one source library"
        )
    return source[0].child_instance


def _reservation_status(service, library, held):
    """Expose contention without leaking a different request or workset."""
    mode = properties(held)["result"].get("claim_kind") if held else None
    if held and mode == "existing_pool":
        return "existing_pool"
    alloc = allocation.allocation_for(service, library)
    link = allocation.active_item(service, alloc)
    if held:
        if (
            mode == "library"
            and link
            and link.relationship_type == allocation.POOL_CLAIM
            and link.child_instance_uid == held.uid
        ):
            return "reserved"
        return "needs_reconciliation"
    if link:
        return (
            "reserved_for_pooling"
            if link.relationship_type == allocation.POOL_CLAIM
            else "reserved_for_bench"
        )
    return "unreserved"


def row(service, euid, work_scope=audience.ORDINARY, pilot_workset_euid=None):
    audience.selected_workset(service, work_scope, pilot_workset_euid)
    demand, requested = load(service, euid)
    audience.require_audience(requested, work_scope, pilot_workset_euid)
    library = source_library(service, demand)
    holds = service._lineages_to_child(library, HOLD)
    well = holds[0].parent_instance if len(holds) == 1 else None
    plate, assignment, reasons = None, None, []
    try:
        if well is None or well.type != "well":
            raise ValueError("The library needs a registered source well")
        plate = plate_for(service, well)
        readiness = "awaiting_index"
        try:
            assignment = member(service, library)
            readiness = "ready_for_selection"
        except ValueError as error:
            reasons.append(str(error))
    except ValueError as error:
        readiness = "awaiting_location"
        reasons.append(str(error))
    complete = fulfilled(service, demand)
    held = None if complete else current_claim(service, demand)
    claim_data = properties(held)["result"] if held else None
    proposals = sorted(
        service._lineages_from_parent(demand, PROPOSED),
        key=lambda link: (link.created_dt, link.uid),
        reverse=True,
    )
    decision = None
    if proposals:
        proposal = proposal_view(service, proposals[0].child_instance.euid)
        decision = {
            key: proposal.get(key)
            for key in ("proposal_euid", "status", "outcome", "decision_receipt_euid")
        }
        if assignment:
            readiness = {
                "PASS": "approved_for_composition",
                "FAIL": "decision_blocked",
            }.get(proposal["outcome"], "awaiting_decision")
    return {
        **requested,
        **audience.scope_fields(pilot_workset_euid),
        "library_euid": library.euid,
        "library_well_euid": well.euid if well else None,
        "library_plate_euid": plate.euid if plate else None,
        "position": properties(well).get("position") if well else None,
        "state": "fulfilled" if complete else ("claimed" if held else "available"),
        "readiness": "fulfilled" if complete else readiness,
        "reasons": reasons,
        "assignment": assignment,
        "claim": claim_data,
        "claim_owned_by_me": bool(
            claim_data and claim_data["actor_euid"] == service.bench_actor_id
        ),
        "reservation_status": None
        if complete
        else _reservation_status(service, library, held),
        "decision": decision,
        "fulfillment": complete,
    }


def list_queue(
    service,
    *,
    platform,
    state,
    cursor,
    limit,
    work_scope=audience.ORDINARY,
    pilot_workset_euid=None,
    request_kind=None,
):
    audience.selected_workset(service, work_scope, pilot_workset_euid)
    obj, edge = generic_instance, generic_instance_lineage
    props = obj.json_addl["properties"]
    clauses = [
        *service._scope(obj),
        obj.is_deleted.is_(False),
        props["command"]["method"].as_string() == REQUEST,
        props["state"].as_string() == "complete",
    ]
    requested = props["command"]["request"]
    requested_scope = requested["work_scope"].as_string()
    if work_scope == audience.PILOT:
        clauses.extend(
            (
                requested_scope == audience.PILOT,
                requested["pilot_workset_euid"].as_string() == pilot_workset_euid,
            )
        )
    else:
        clauses.append(
            or_(requested_scope.is_(None), requested_scope == audience.ORDINARY)
        )
    if platform:
        clauses.append(props["command"]["request"]["platform"].as_string() == platform)
    if request_kind:
        clauses.append(requested["request_kind"].as_string() == request_kind)
    if state != "all":
        complete = exists(
            select(1).where(
                *service._scope(edge),
                edge.is_deleted.is_(False),
                edge.parent_instance_uid == obj.uid,
                edge.relationship_type == FULFILLED,
            )
        )
        clauses.append(complete if state == "fulfilled" else ~complete)
    if cursor:
        clauses.append(obj.uid > cursor)
    found = service.session.scalars(
        select(obj).where(*clauses).order_by(obj.uid).limit(limit + 1)
    ).all()
    return {
        "items": [
            row(service, item.euid, work_scope, pilot_workset_euid)
            for item in found[:limit]
        ],
        "next_cursor": found[limit - 1].uid if len(found) > limit else None,
    }


def change_claim(service, request, *, releasing):
    demand, facts = load(service, request["demand_euid"])
    work_scope, workset = (
        request.get("work_scope", audience.ORDINARY),
        request.get("pilot_workset_euid"),
    )
    audience.selected_workset(service, work_scope, workset)
    audience.require_audience(facts, work_scope, workset)
    lock_records(service.session, [demand])
    if fulfilled(service, demand):
        raise RevisionConflict("The pooling work was already fulfilled")
    current = current_claim(service, demand)
    if (
        current
        and properties(current)["result"]["actor_euid"] != service.bench_actor_id
    ):
        raise RevisionConflict("Another operator owns this pooling claim")
    if releasing:
        if current is None:
            raise RevisionConflict("There is no active claim to release")
        if current.euid != request["claim_euid"]:
            raise RevisionConflict(
                "The pooling claim changed. Review the current claim."
            )
        kind = properties(current)["result"].get("claim_kind")
        if kind == "library":
            alloc = allocation.allocation_for(service, source_library(service, demand))
            allocation.free(service, alloc, current)
        # Historical demand-only claims may be explicitly closed. Never
        # allocate on replay or disturb a different physical reservation.
        service._edge(current, service.receipt, RELEASE)
        detail = {"released_claim_euid": current.euid}
    else:
        if current:
            raise RevisionConflict(
                "This operator already holds the claim. Recover the original claim receipt."
            )
        kind = request["claim_kind"]
        detail = {}
        if kind == "library":
            library = source_library(service, demand)
            alloc = allocation.assign(service, library, service.receipt, pooling=True)
            detail = {"allocation_euid": alloc.euid, "library_euid": library.euid}
        elif kind != "existing_pool" or facts["request_kind"] != "resequencing":
            raise ValueError(
                "Only a resequencing request can claim an existing pool draw"
            )
        service._edge(demand, service.receipt, CLAIM)
    apply_guarded_fields(
        service.session,
        demand,
        {"bstatus": "available" if releasing else "claimed"},
        expected_revision=demand.record_revision,
    )
    return {
        **detail,
        "claim_kind": kind,
        "demand_euid": demand.euid,
        "actor_euid": service.bench_actor_id,
        "operator": service.email,
        "recorded_at": service.receipt.created_dt.isoformat(),
    }


def claims_for_use(service, request, selections, *, kind):
    """Resolve exact receipts on the locked demands, including for same-actor retries."""
    expected = dict(request.get("pooling_claim_euids", {}))
    portions = {}
    for demand, library in selections:
        held = current_claim(service, demand)
        receipt = expected.pop(demand.euid, None)
        if held is None and receipt is None:
            continue
        if held is None or receipt != held.euid:
            raise RevisionConflict(
                "The pooling claim changed. Review the current claim."
            )
        result = properties(held)["result"]
        if result["actor_euid"] != service.bench_actor_id:
            raise RevisionConflict("Another operator owns this pooling claim")
        if result.get("claim_kind") != kind:
            raise RevisionConflict(
                "This claim does not cover that operation. Reconcile or release it first."
            )
        if kind == "library":
            if library.uid in portions:
                raise RevisionConflict(
                    "Multiple claims name one portion. Reconcile them."
                )
            portions[library.uid] = held.uid
        service._edge(held, service.receipt, "fulfilled_pooling_claim")
    if expected:
        raise ValueError("Pooling claims must belong to the selected requests")
    return portions


def _selection(service, request, demand_euids, *, lock):
    """Each selected need must be satisfied by a fresh incoming library, even on a top-off."""
    requests = [load(service, euid) for euid in sorted(demand_euids)]
    if requests and lock:
        lock_records(service.session, [demand for demand, _ in requests])
    wells = {service._holder(euid).euid for euid in request["source_well_euids"]}
    selected = []
    for demand, facts in requests:
        audience.require_audience(
            facts,
            request.get("work_scope", audience.ORDINARY),
            request.get("pilot_workset_euid"),
        )
        if fulfilled(service, demand):
            raise RevisionConflict(
                "A selected pooling request has already been fulfilled"
            )
        if (
            facts["purpose"] != request.get("purpose")
            or facts["platform"] != request["platform"]
        ):
            raise ValueError(
                "All selected requests must match the pool purpose and platform"
            )
        if (
            facts["request_kind"] == "top_off"
            and request.get("prior_pool_euid") != facts["target_pool_euid"]
        ):
            raise ValueError("The requested top-off belongs to a different pool")
        if (
            facts["request_kind"] == "repool"
            and request.get("prior_pool_euid") == facts["prior_pool_euid"]
        ):
            raise ValueError("Repool into a different physical pool")
        library = source_library(service, demand)
        locations = service._lineages_to_child(library, HOLD)
        if len(locations) != 1 or locations[0].parent_instance.euid not in wells:
            raise RevisionConflict(
                "The requested library is missing from the newly selected source wells"
            )
        selected.append((demand, library))
    return selected


def validate_selection(service, request, demand_euids):
    """A proposal records the requested membership and takes no ownership."""
    selected = _selection(service, request, demand_euids, lock=False)
    return [demand for demand, _ in selected]


def authorize_selection(service, request, portions):
    """Apply the physical owner check only to the incoming portions."""
    selected = _selection(
        service, request, request.get("pooling_demand_euids", []), lock=True
    )
    claims = claims_for_use(service, request, selected, kind="library")
    allocation.authorize_transfer(service, portions, None, pooling_claims=claims)
    return [demand for demand, _ in selected]


def finish(service, demands):
    for demand in demands:
        service._edge(demand, service.receipt, FULFILLED)
        apply_guarded_fields(
            service.session,
            demand,
            {"bstatus": "fulfilled"},
            expected_revision=demand.record_revision,
        )


def fulfill_draw(service, request, membership):
    ids = request.get("pooling_demand_euids", [])
    if len(set(ids)) != len(ids):
        raise ValueError("Select each resequencing demand once")
    demands = [load(service, key) for key in sorted(ids)]
    if demands:
        lock_records(service.session, [demand for demand, _ in demands])
    libraries = {m["library_euid"] for m in membership}
    selected = []
    for demand, facts in demands:
        audience.require_audience(
            facts,
            request.get("work_scope", audience.ORDINARY),
            request.get("pilot_workset_euid"),
        )
        library = source_library(service, demand)
        if facts["request_kind"] != "resequencing" or library.euid not in libraries:
            raise ValueError(
                "Only an outstanding resequencing request for an actual drawn library can close with a draw"
            )
        if fulfilled(service, demand) or request["run_euid"] == facts["prior_run_euid"]:
            raise RevisionConflict(
                "The request needs an unfulfilled, subsequent sequencing run"
            )
        selected.append((demand, library))
    claims_for_use(service, request, selected, kind="existing_pool")
    finish(service, [demand for demand, _ in selected])
