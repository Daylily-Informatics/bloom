"""Owner evidence for a signed contribution. This module never requests physical work."""

from datetime import datetime

from daylily_tapdb.revisions import RevisionConflict, lock_records

from bloom_lims.domain import bench_allocation as allocation
from bloom_lims.domain import bench_fulfillment as fulfillment
from bloom_lims.domain import bench_inventory as inventory
from bloom_lims.domain.labware import (
    DESTRUCTION_STATES,
    HOLD,
    OPERATION_OUTPUT,
    identity,
    properties,
)
from bloom_lims.domain.pool_history import _observed_registration, run_evidence

METHODS = {"record_run_chronology", "record_library_viability"}
CLOCK = "recorded_sequencing_time"
ASSESSMENT = "assesses_observed_library"
OBSERVATION = "assessed_member_observation"
AT_TIME = "assessed_run_chronology"
ORIGINAL = "bench_original_biospecimen"
COMPLETION = "bench_finished_by_command"


def bloom_reference(obj, kind, revision):
    return {
        "service": "bloom",
        "object_kind": kind,
        "euid": obj.euid,
        "tenant_id": str(obj.tenant_id),
        "target_euid_spec_version": identity(obj)["euid_spec_version"],
        "revision": revision,
    }


def _current_clock(service, run):
    return fulfillment.single_edge(fulfillment.incoming_active(service, run, CLOCK))


def _linked(service, parent, relation, child):
    return any(
        edge.child_instance_uid == child.uid
        for edge in service._lineages_from_parent(parent, relation)
    )


def _assessment(service, library, observed, clock):
    if clock is None:
        return None
    return fulfillment.single_edge(
        [
            edge
            for edge in fulfillment.incoming_active(service, library, ASSESSMENT)
            if _linked(service, edge.parent_instance, OBSERVATION, observed)
            and _linked(service, edge.parent_instance, AT_TIME, clock.parent_instance)
        ]
    )


def _replace(service, old, target, relation, request):
    previous = old.parent_instance.euid if old is not None else None
    if previous != request["expected_previous_receipt_euid"]:
        raise RevisionConflict(
            "The evidence changed. Resolve the current receipt before replacing it"
        )
    edge = service._edge(service.receipt, target, relation)
    service._close_placement(old, edge)
    service._dewey_evidence(
        service.receipt, request["evidence"], "operation_specific_evidence"
    )


def _statement(edge):
    return properties(edge.parent_instance)["command"]["request"]


def _observations(service, library):
    witnessed = {
        edge.child_instance.euid
        for edge in service._lineages_from_parent(library, "observed_member_attributed")
    }
    for row in run_evidence(service, library)["observations"]:
        attributed = (
            row["member_status"] == "attributed"
            and row["observed_receipt_euid"] in witnessed
        )
        yield row, attributed


def _retained(service, item):
    return _stock_evidence(
        service, inventory.current_portion(service, service._source(item))
    )


def _reserve(service, context, portion_euid, platform):
    # Resolve from this Test's signed hold before reading any named stock.
    matches = []
    for edge in service._lineages_from_parent(context, "signed_held_portion"):
        hold = edge.child_instance
        signed = properties(hold)["command"]["request"]
        if platform not in signed["required_platforms"]:
            continue
        for entry in service._lineages_from_parent(hold, "held_material"):
            if entry.child_instance.euid == portion_euid:
                matches.append((entry.child_instance, hold, signed))
    if not matches:
        raise LookupError("No signed reserve for this Test, platform and portion")
    if len(matches) != 1:
        raise RevisionConflict("Conflicting reserve history")
    portion, hold, signed = matches[0]
    stock = _stock_evidence(service, portion)
    return {
        **stock,
        "disposition_euid": signed["disposition_euid"],
        "disposition_revision": signed["disposition_revision"],
        "hold_receipt": bloom_reference(hold, "held-portion", hold.record_revision),
    }


def _stock_evidence(service, portion):
    amount = inventory.measured(service, portion)
    qc, decision = service._qc(portion)
    holder = fulfillment.single_edge(service._lineages_to_child(portion, HOLD))
    reservation = allocation.active_item(
        service, allocation.allocation_for(service, portion)
    )
    qc_record = service._require(decision) if decision else None
    amount_record = service._require(amount["receipt_euid"]) if amount else None
    state = "unknown"
    if qc == "fail" or (
        holder and (holder.parent_instance.bstatus or "").lower() in DESTRUCTION_STATES
    ):
        state = "unusable"
    elif amount and amount["state"] == "measured":
        if amount["value"] == 0:
            state = "exhausted"
        elif amount["value"] > 0 and qc == "pass" and holder:
            state = "usable"
    return {
        "portion_euid": portion.euid,
        "portion": bloom_reference(portion, "portion", portion.record_revision),
        "holder_euid": holder.parent_instance.euid if holder else None,
        "state": state,
        "amount": amount,
        "qc_state": qc,
        "qc_decision_euid": decision,
        "qc_receipt": bloom_reference(
            qc_record, "material-qc", qc_record.record_revision
        )
        if qc_record
        else None,
        "measurement_receipt": bloom_reference(
            amount_record, "usable-amount", amount_record.record_revision
        )
        if amount_record
        else None,
        "reservation_euid": reservation.euid if reservation else None,
        "available": state == "usable" and reservation is None,
    }


def _preparation(service, item, platform):
    completion = fulfillment.single_edge(
        service._lineages_from_parent(item, COMPLETION)
    )
    if completion is None:
        return None
    receipt = completion.child_instance
    result = properties(receipt)
    if result.get("state") != "complete":
        return None
    edge = fulfillment.single_edge(
        [
            output
            for output in service._lineages_from_parent(receipt, OPERATION_OUTPUT)
            if (
                output.child_instance.category,
                output.child_instance.type,
                output.child_instance.subtype,
            )
            == ("material", "library", platform.lower())
        ]
    )
    if edge is None:
        return None
    return service._require(edge.child_instance.euid), receipt


def _frozen_memberships(service, library, scope):
    """Identify direct library-to-pool edges present at the qualified revision."""
    frozen = properties(scope)["result"]
    if (
        frozen.get("issues")
        or library.euid in frozen["excluded_library_euids"]
        or not _linked(service, library, "planned_scope_member", scope)
    ):
        return {}
    paths = {}
    for member in frozen["members"]:
        if member["library_euid"] != library.euid:
            continue
        for path in member["contributions"]:
            edges = path["pool_path_edge_euids"]
            if len(edges) == 1 and edges[0]:
                paths.setdefault(path["pool_euid"], set()).add(edges[0])
    if not paths:
        return {}
    pools = {
        edge.parent_instance.euid: edge.parent_instance
        for edge in service._lineages_to_child(scope, "planned_scope_pool")
    }
    memberships = {}
    for edge in service._lineages_to_child(scope, "eligibility_of_frozen_pool"):
        qualification = edge.parent_instance
        work = properties(qualification)
        if work["state"] != "complete":
            continue
        actual = work["result"]
        pool = pools.get(actual["pool_euid"])
        if (
            pool is None
            or pool.euid not in paths
            or not _linked(service, qualification, "contributes_to_pool", pool)
        ):
            continue
        if not any(
            all(
                qualified[key] == actual[key]
                for key in (
                    "pool_euid",
                    "pool_revision",
                    "proposal_euid",
                    "decision_receipt_euid",
                )
            )
            for qualified in frozen["pool_qualifications"]
        ):
            continue
        for edge_euid in paths[pool.euid]:
            memberships[(pool.euid, edge_euid)] = (
                pool,
                actual["pool_revision"],
                qualification.uid,
            )
    return memberships


def _pool_contributions(service, item, library, scope):
    """Report only the actual demand fills attributed to this signed member and scope."""
    from bloom_lims.domain.pooling_queue import FULFILLED, LIBRARY, REQUEST

    rows = []
    memberships = _frozen_memberships(service, library, scope)
    if not memberships:
        return rows
    # The qualifying operation may have added a different library. Recover this
    # member's own receipt through its contribution and the exact frozen edge.
    for edge in service._lineages_from_parent(library, "library_contribution"):
        composition = edge.child_instance
        work = properties(composition)
        if work["state"] != "complete":
            continue
        actual = work["result"]
        contributions = [
            row
            for row in actual["contributions"]
            if row["library_euid"] == library.euid
            and (actual["pool_euid"], row["membership_edge_euid"]) in memberships
        ]
        if len(contributions) != 1:
            continue
        pool, revision, qualified_uid = memberships[
            (actual["pool_euid"], contributions[0]["membership_edge_euid"])
        ]
        if actual["pool_revision"] > revision or (
            composition.uid != qualified_uid
            and not _linked(service, composition, "contributes_to_pool", pool)
        ):
            continue
        for fill in service._lineages_to_child(composition, FULFILLED):
            demand = fill.parent_instance
            data = properties(demand)
            request = data["command"]["request"]
            if (
                data["state"] != "complete"
                or data["command"]["method"] != REQUEST
                or request["origin"] != "plan"
                or request["purpose"] != actual["purpose"]
                or not _linked(service, demand, LIBRARY, library)
                or not _linked(
                    service, demand, "pooling_requested_for_bench_item", item
                )
            ):
                continue
            proposal = fulfillment.parent(
                service, composition, "admitted_pool_proposal"
            )
            decision = fulfillment.parent(
                service, composition, "authorized_pool_commit"
            )
            if (
                proposal is None
                or proposal.euid != actual["proposal_euid"]
                or decision is None
                or decision.euid != actual["decision_receipt_euid"]
            ):
                continue
            rows.append(
                {
                    **contributions[0],
                    "workflow_action": request.get("workflow_action"),
                    "demand": bloom_reference(
                        demand, "pooling-demand", demand.record_revision
                    ),
                    "composition": bloom_reference(
                        composition, "pool-composition", composition.record_revision
                    ),
                    "decision": bloom_reference(
                        decision, "pool-decision", decision.record_revision
                    ),
                    "proposal": bloom_reference(
                        proposal, "pool-proposal", proposal.record_revision
                    ),
                    "purpose": actual["purpose"],
                    "demand_euid": demand.euid,
                    "request_kind": request["request_kind"],
                    "operation_receipt_euid": composition.euid,
                    "pool_euid": actual["pool_euid"],
                    "pool_revision": actual["pool_revision"],
                    "proposal_euid": actual["proposal_euid"],
                    "decision_receipt_euid": actual["decision_receipt_euid"],
                }
            )
    return rows


def _candidate(service, item, library, preparation, observation, method):
    run = service._require(observation["observed_run_euid"])
    registration = _observed_registration(service, run)
    if not registration or registration["platform"] != properties(item)["platform"]:
        return None
    observed = service._require(observation["observed_receipt_euid"])
    scope = service._require(observation["scope_receipt_euid"])
    clock = _current_clock(service, run)
    assessment = _assessment(service, library, observed, clock)
    viability = {"state": "unknown", "receipt_euid": None, "receipt": None}
    if assessment is not None:
        statement = _statement(assessment)
        viability = {
            "receipt_euid": assessment.parent_instance.euid,
            "receipt": bloom_reference(
                assessment.parent_instance,
                "library-viability",
                assessment.parent_instance.record_revision,
            ),
            **{k: statement[k] for k in ("state", "method", "assessed_at", "evidence")},
        }
    return {
        "bench_item_euid": item.euid,
        "input_portion_euid": service._source(item).euid,
        "library_euid": library.euid,
        "library": bloom_reference(library, "library", library.record_revision),
        "library_preparation_receipt_euid": preparation.euid,
        "observed_run_euid": run.euid,
        "registration_receipt_euid": registration["registration_receipt_euid"],
        "registration": registration,
        "observed_receipt_euid": observed.euid,
        "observed_receipt": bloom_reference(
            observed, "pool-reconciliation", observed.record_revision
        ),
        "observed_key": observation["observed_key"],
        "scope_receipt_euid": scope.euid,
        "scope_key": observation["scope_key"],
        "carrier_euid": observation["carrier_euid"],
        "dataset": observation["dataset"],
        "owy_state_status": observation["owy_state_status"],
        "pool_contributions": _pool_contributions(service, item, library, scope),
        "chronology_receipt_euid": clock.parent_instance.euid if clock else None,
        "chronology": bloom_reference(
            clock.parent_instance,
            "run-chronology",
            clock.parent_instance.record_revision,
        )
        if clock
        else None,
        "sequenced_at": _statement(clock)["sequenced_at"] if clock else None,
        "method": method,
        "viability": viability,
    }


def _select(result):
    rows = result["candidates"]
    if result["unresolved"]:
        return "unresolved"
    if not rows:
        return "no_sequenced_library"
    if any(row["sequenced_at"] is None for row in rows):
        return "chronology_unknown"
    rows.sort(key=lambda row: datetime.fromisoformat(row["sequenced_at"]), reverse=True)
    if len(rows) > 1 and datetime.fromisoformat(
        rows[0]["sequenced_at"]
    ) == datetime.fromisoformat(rows[1]["sequenced_at"]):
        return "ambiguous"
    result["selected"] = rows[0]
    return "resolved"


class WorkflowEvidence:
    def record_run_chronology(self, request):
        run = self._require(request["observed_run_euid"])
        lock_records(self.session, [run])
        registration = _observed_registration(self, run)
        if not registration:
            raise ValueError("Chronology requires an actual registered observed run")
        _replace(self, _current_clock(self, run), run, CLOCK, request)
        return {
            "observed_run_euid": run.euid,
            "registration_receipt_euid": registration["registration_receipt_euid"],
            "sequenced_at": request["sequenced_at"],
        }

    def record_library_viability(self, request):
        library = self._require(request["library_euid"])
        run = self._require(request["observed_run_euid"])
        observed = self._require(request["observed_receipt_euid"])
        lock_records(self.session, [library, run, observed])
        if not any(
            attributed
            and row["observed_run_euid"] == run.euid
            and row["observed_receipt_euid"] == observed.euid
            for row, attributed in _observations(self, library)
        ):
            raise ValueError("The library lacks this current observed membership")
        clock = _current_clock(self, run)
        if (
            clock is None
            or clock.parent_instance.euid != request["chronology_receipt_euid"]
        ):
            raise RevisionConflict(
                "A current observed run chronology receipt is required"
            )
        if datetime.fromisoformat(request["assessed_at"]) < datetime.fromisoformat(
            _statement(clock)["sequenced_at"]
        ):
            raise ValueError("The assessment precedes the observed run")
        previous = _assessment(self, library, observed, clock)
        _replace(self, previous, library, ASSESSMENT, request)
        self._edge(self.receipt, observed, OBSERVATION)
        self._edge(self.receipt, clock.parent_instance, AT_TIME)
        return {
            k: request[k]
            for k in (
                "library_euid",
                "observed_run_euid",
                "observed_receipt_euid",
                "chronology_receipt_euid",
                "assessed_at",
                "method",
                "state",
            )
        }

    def recovery_evidence(
        self,
        *,
        atlas_test_tenant_id,
        atlas_test_euid,
        source_material_euid,
        platform,
        reserve_portion_euid=None,
    ):
        context = fulfillment.find(
            self, fulfillment.test_key(atlas_test_tenant_id, atlas_test_euid)
        )
        if context is None:
            raise LookupError("No fulfillment for this ordered Test")
        source = self._require(source_material_euid)
        result = {
            "atlas_test_tenant_id": str(atlas_test_tenant_id),
            "atlas_test_euid": atlas_test_euid,
            "source_material_euid": source.euid,
            "platform": platform,
            "status": "unresolved",
            "selected": None,
            "candidates": [],
            "retained": [],
            "unresolved": [],
        }
        try:
            result["workflow_plan"] = fulfillment.adopted_workflow(self, context)
            self._resolve_evidence(result, context, source, platform)
            if reserve_portion_euid is not None:
                if source.euid == reserve_portion_euid:
                    raise ValueError("A selected portion cannot be its own reserve")
                result["reserve"] = _reserve(
                    self, context, reserve_portion_euid, platform
                )
        except RevisionConflict:
            result.update(status="ambiguous", selected=None)
            result["unresolved"].append({"reason": "conflicting_native_lineage"})
        return result

    def _resolve_evidence(self, result, context, source, platform):
        original = {
            edge.parent_instance_uid
            for edge in self._lineages_to_child(source, ORIGINAL)
        }
        items = [
            edge.child_instance
            for edge in self._lineages_from_parent(context, fulfillment.TEST_ITEMS)
            if edge.child_instance_uid in original
            and properties(edge.child_instance)["state"]
            not in {"cancelled", "abandoned"}
        ]
        picks = [
            item for item in items if properties(item)["origin"] == "atlas_verification"
        ]
        if not picks:
            raise LookupError(
                "This contribution has no active signed pick for the ordered Test"
            )
        if len(picks) > 1:
            raise RevisionConflict("Multiple active picks match the contribution")
        pick = picks[0]
        group = fulfillment.group_for(self, pick)
        review = fulfillment.signed_review(self, pick)
        if group is None or review is None or self._source(pick).uid != source.uid:
            result["unresolved"].append({"reason": "missing_signed_contribution"})
            return
        if platform not in properties(group)["required_platforms"]:
            raise ValueError("This platform is outside the signed contribution")
        method = properties(review)["command"]["request"].get("method")
        result.update(method=method, signed_review_publication_euid=review.euid)
        if not method:
            result["unresolved"].append({"reason": "missing_method_revision"})
        retained = {}
        observed = {}
        for item in items:
            facts = properties(item)
            if facts["stage"] not in {"quant", "library_prep"}:
                continue
            if facts["stage"] == "library_prep" and facts["platform"] != platform:
                continue
            bound = fulfillment.signed_review(self, item)
            if (
                bound is None
                or bound.uid != review.uid
                or not _linked(self, group, fulfillment.GROUP_ITEMS, item)
            ):
                result["unresolved"].append(
                    {"reason": "unbound_contribution", "bench_item_euid": item.euid}
                )
                continue
            if facts["stage"] == "quant":
                row = _retained(self, item)
                retained[row["portion_euid"]] = row
                continue
            if facts["origin"] != "plan" or facts["state"] != "completed":
                continue
            prep = _preparation(self, item, platform)
            if prep is None:
                result["unresolved"].append(
                    {
                        "reason": "preparation_output_missing",
                        "bench_item_euid": item.euid,
                    }
                )
                continue
            library, preparation = prep
            for observation, attributed in _observations(self, library):
                candidate = (
                    _candidate(self, item, library, preparation, observation, method)
                    if attributed
                    else None
                )
                if candidate is None:
                    result["unresolved"].append(
                        {
                            "reason": "observed_membership_unresolved",
                            "library_euid": library.euid,
                            "observed_receipt_euid": observation[
                                "observed_receipt_euid"
                            ],
                        }
                    )
                    continue
                observed[(library.uid, observation["observed_receipt_euid"])] = (
                    candidate
                )
        result["retained"] = list(retained.values())
        result["candidates"] = list(observed.values())
        result["status"] = _select(result)
