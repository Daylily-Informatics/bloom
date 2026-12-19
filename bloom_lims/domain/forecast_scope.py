"""Physical workset and instrument authority for a measured resequencing request."""

import json
import os

from bloom_lims.domain.labware import (
    OPERATION_OUTPUT,
    WORKSET_MEMBERSHIP,
    labware_edge,
    properties,
)
from bloom_lims.domain.pool_history import run_evidence

PILOT = "pilot-exercise"
ORDINARY = "ordinary"
POOL_WORKSET = "restricted_to_forecast_workset"


def scope_fields(workset_euid=None):
    return {
        "work_scope": PILOT if workset_euid else ORDINARY,
        "pilot_workset_euid": workset_euid,
        "visibility": "TESTING" if workset_euid else ORDINARY,
    }


def nominated_ids(service):
    raw = os.environ.get("BLOOM_FORECAST_PILOT_WORKSETS_JSON")
    if not raw:
        return []
    try:
        registry = json.loads(raw)
        if not isinstance(registry, dict):
            raise ValueError
        ids = registry.get(str(service.tenant_id), [])
        if not isinstance(ids, list) or not all(
            isinstance(v, str) and v.strip() for v in ids
        ):
            raise ValueError
        return sorted(set(ids))
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid configured forecast pilot workset registry") from exc


def selected_workset(service, work_scope, workset_euid):
    if work_scope == ORDINARY and not workset_euid:
        return None
    if work_scope != PILOT or not workset_euid:
        raise ValueError(
            "Select a single explicit pilot workset for pilot-exercise work"
        )
    if workset_euid not in nominated_ids(service):
        raise PermissionError(
            "This workset is not nominated for the authenticated tenant's forecasting pilot"
        )
    workset = service._require(workset_euid)
    if (workset.category, workset.type) != ("subject", "workset"):
        raise ValueError("The nominated pilot entity must be a native workset")
    return workset


def scopes(service):
    items = []
    for euid in nominated_ids(service):
        workset = selected_workset(service, PILOT, euid)
        items.append({**scope_fields(euid), "name": workset.name, "label": "TESTING"})
    return {"items": items}


def direct_enrollment(service, obj, workset):
    for edge in service._lineages_to_child(obj, WORKSET_MEMBERSHIP):
        if edge.parent_instance_uid == workset.uid:
            return {
                "membership_edge_euid": edge.euid,
                "enrollment_receipt_euid": labware_edge(edge).get(
                    "operation_receipt_euid"
                ),
                "enrollment_basis": "workset_member",
            }
    return None


def library_enrollment(service, library, workset):
    if (library.category, library.type) != ("material", "library"):
        return None
    direct = direct_enrollment(service, library, workset)
    if direct:
        return direct
    # An operator can prepare a library in an individual Test's work and subsequently
    # enroll it as an actual named member of a pool frozen within a shared workset.
    for member_edge in service._lineages_from_parent(library, "planned_scope_member"):
        scope = member_edge.child_instance
        data = properties(scope)
        command = data.get("command", {})
        if (
            data.get("state") != "complete"
            or command.get("method") != "record_pool_scope"
            or command.get("workset_euid") != workset.euid
            or service._lineages_from_parent(scope, "revised_pool_scope")
        ):
            continue
        result = data["result"]
        if not any(m["library_euid"] == library.euid for m in result["members"]):
            continue
        pools = service._lineages_to_child(scope, "planned_scope_pool")
        if pools and all(
            direct_enrollment(service, edge.parent_instance, workset) for edge in pools
        ):
            return {
                "membership_edge_euid": member_edge.euid,
                "enrollment_receipt_euid": scope.euid,
                "enrollment_basis": "frozen_member_of_workset_pool",
            }
    return None


def instrument_use(service, instrument):
    if instrument is None or (instrument.category, instrument.type) != (
        "equipment",
        "sequencer",
    ):
        return "unresolved", None
    designation = properties(instrument).get("operational_use")
    for edge in service._lineages_to_child(instrument, OPERATION_OUTPUT):
        receipt = edge.parent_instance
        native = properties(receipt)
        if (
            native.get("state") == "complete"
            and native.get("command", {}).get("method") == "declare_testing_instrument"
            and native.get("result", {}).get("instrument", {}).get("euid")
            == instrument.euid
        ):
            return (
                "TESTING" if designation == "TESTING" else "unresolved"
            ), receipt.euid
    # Only a positive designation on the owner's actual equipment record is operational.
    return ("PRODUCTION" if designation == "PRODUCTION" else "unresolved"), None


def run_instrument(service, run):
    links = service._lineages_to_child(run, "run_sequencer")
    return links[0].parent_instance if len(links) == 1 else None


def library_plan_work(service, library):
    items = []
    for origin in service._lineages_to_child(library, OPERATION_OUTPUT):
        receipt = origin.parent_instance
        data = properties(receipt)
        if (
            data.get("state") != "complete"
            or (data.get("result", {}).get("material") or {}).get("euid")
            != library.euid
        ):
            continue
        for edge in service._lineages_to_child(receipt, "bench_finished_by_command"):
            work = edge.parent_instance
            facts = properties(work)
            if facts.get("stage") == "library_prep" and facts.get("origin") == "plan":
                items.append(
                    {
                        "bench_item_euid": work.euid,
                        "library_preparation_receipt_euid": receipt.euid,
                        "plan_id": facts["plan_id"],
                        "atlas_test_euid": facts["atlas_test_euid"],
                    }
                )
    return items


def forecast_scope(
    service, library, requested_run, workset_euid=None, carrier_euid=None
):
    workset = selected_workset(
        service, PILOT if workset_euid else ORDINARY, workset_euid
    )
    evidence = run_evidence(service, library, requested_run, carrier_euid)
    registration = evidence["registration"]
    actual = (
        registration.get("observed_run_euid")
        if registration["status"] == "resolved"
        else None
    )
    run = service._require(actual) if actual else None
    instrument = run_instrument(service, run) if run is not None else None
    classification, declaration = instrument_use(service, instrument)
    replay = registration.get("mode") == "historical_replay"
    rows = evidence["historical_references"] if replay else evidence["observations"]
    status = "replay_mapped" if replay else "attributed"
    relation = "replay_member_attributed" if replay else "observed_member_attributed"
    attributed = [
        r
        for r in rows
        if r["member_status"] == status
        and r["run_euid"] == actual
        and (
            not replay
            or (
                r.get("source_reconciliation_receipt_euid")
                == registration["source_reconciliation_receipt_euid"]
                and (not workset or r["workset_euid"] == workset.euid)
            )
        )
    ]
    linked = {
        edge.child_instance.euid
        for edge in service._lineages_from_parent(library, relation)
    }
    witnessed = sorted({r["observed_receipt_euid"] for r in attributed} & linked)
    proof = library_enrollment(service, library, workset) if workset else None
    reasons = []
    plan_work = library_plan_work(service, library)
    if len(witnessed) != 1:
        reasons.append(
            "observed_member_unresolved"
            if not witnessed
            else "select_specific_observed_carrier"
        )
    # Atlas owns the buyer and the approved method. Bloom owns the equipment declaration and attribution.
    planned_replay = (
        not workset and classification == "TESTING" and declaration and plan_work
    )
    if replay and (classification != "TESTING" or not (workset or planned_replay)):
        reasons.append(
            "testing_replay_requires_declared_instrument_and_plan_or_pilot_workset"
        )
    elif (
        classification != ("TESTING" if workset else "PRODUCTION")
        and not planned_replay
    ):
        reasons.append("instrument_scope_unresolved_or_mismatched")
    if workset and (
        not proof or properties(library).get("operational_use") != "TESTING"
    ):
        reasons.append("testing_library_workset_enrollment_required")
    if not workset and (
        properties(library).get("operational_use")
        in {"TESTING", "HISTORICAL_REFERENCE"}
        or any(
            library_enrollment(service, library, selected_workset(service, PILOT, w))
            for w in nominated_ids(service)
        )
    ):
        reasons.append("library_requires_explicit_pilot_workset")
    return {
        **scope_fields(workset_euid),
        "requested_run_euid": requested_run,
        "run_euid": actual or requested_run,
        "workset_euid": workset_euid,
        "library_euid": library.euid,
        "instrument_euid": instrument.euid if instrument is not None else None,
        "instrument_revision": instrument.record_revision
        if instrument is not None
        else None,
        "instrument_classification": classification,
        "instrument_declaration_receipt_euid": declaration,
        "instrument_is_testing": {"TESTING": True, "PRODUCTION": False}.get(
            classification
        ),
        "library_enrolled": bool(proof),
        "membership_edge_euid": None,
        "enrollment_receipt_euid": None,
        "observed_member_receipt_euid": witnessed[0] if len(witnessed) == 1 else None,
        "observed_member_receipt_euids": witnessed,
        **(
            {
                "mode": registration["mode"],
                "member_status": registration["member_status"],
                "planned_run_euid": registration["planned_run_euid"],
                "planned_carrier_euid": registration["planned_carrier_euid"],
                "observed_carrier_euid": registration["observed_carrier_euid"],
                "replay_workset_euid": registration["workset_euid"],
                "source_reconciliation_receipt_euid": registration[
                    "source_reconciliation_receipt_euid"
                ],
                "source_reconciliation_key": registration["source_reconciliation_key"],
                "source_library_euid": registration["source_library_euid"],
                "replay_mapping": registration["replay_mapping"],
                "physical_continuity_claimed": False,
            }
            if replay
            else {}
        ),
        "library_plan_work": plan_work,
        **(proof or {}),
        "eligible": not reasons,
        "reasons": reasons,
    }


def require_audience(facts, work_scope, workset_euid):
    if (facts.get("work_scope", ORDINARY), facts.get("pilot_workset_euid")) != (
        work_scope,
        workset_euid,
    ):
        raise LookupError("The requested pooling work is outside the selected queue")


def check_pool_audience(service, pool, workset):
    allowed = {
        e.parent_instance.euid for e in service._lineages_to_child(pool, POOL_WORKSET)
    }
    if allowed and allowed != ({workset.euid} if workset else set()):
        raise PermissionError(
            "This sequencing pool is restricted to its recorded pilot workset"
        )
    if workset and not direct_enrollment(service, pool, workset):
        raise PermissionError("The physical pool is outside the selected pilot workset")


def check_selection(service, request, destination_tube, prior, members):
    workset = selected_workset(
        service, request.get("work_scope", ORDINARY), request.get("pilot_workset_euid")
    )
    if prior:
        check_pool_audience(service, prior, workset)
    if workset:
        if not direct_enrollment(service, destination_tube, workset):
            raise PermissionError(
                "Select a destination tube enrolled in this pilot workset"
            )
        for item in members:
            library = service._require(item["library_euid"])
            if properties(library).get(
                "operational_use"
            ) != "TESTING" or not library_enrollment(service, library, workset):
                raise PermissionError(
                    "Every library in the proposed pilot pool must have its own TESTING workset enrollment"
                )
    return workset


def check_acquisition(service, request, pools, carriers, instrument):
    workset = selected_workset(
        service, request.get("work_scope", ORDINARY), request.get("pilot_workset_euid")
    )
    for pool in pools:
        check_pool_audience(service, pool, workset)
    if workset:
        if instrument_use(service, instrument)[0] != "TESTING":
            raise PermissionError(
                "Register or draw the pilot pool only on native declared TESTING equipment"
            )
        if any(
            not direct_enrollment(service, carrier, workset) for carrier in carriers
        ):
            raise PermissionError(
                "The selected physical carrier must belong to the same pilot workset"
            )
    return workset


def check_observed_hardware(service, pools, carriers, instrument):
    """A reported acquisition can name a restricted pool only on its authorized equipment."""
    restrictions = {
        edge.parent_instance.euid
        for pool in pools
        for edge in service._lineages_to_child(pool, POOL_WORKSET)
    }
    if not restrictions:
        return
    if len(restrictions) != 1 or not carriers:
        raise PermissionError(
            "An observation of a restricted pool needs its recorded workset and actual carrier"
        )
    workset_euid = next(iter(restrictions))
    check_acquisition(service, scope_fields(workset_euid), pools, carriers, instrument)
