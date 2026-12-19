"""Bind a supplemental demand to its active Ekman decision and native Bloom evidence."""

from daylily_tapdb.revisions import RevisionConflict, lock_records

from bloom_lims.domain import bench_fulfillment as fulfillment
from bloom_lims.domain.bench import BenchService
from bloom_lims.domain.forecast_scope import library_plan_work
from bloom_lims.domain.labware import properties
from bloom_lims.domain.workflow_evidence import CLOCK, ORIGINAL

PLATFORMS = {"ILMN": "illumina", "ONT": "ont", "ULTIMA": "ultima"}


def _workflow(service, item):
    context = fulfillment.context_for(service, item)
    if context is None:
        return None, None
    return context, fulfillment.adopted_workflow(service, context)


def authorize(service, request, library, anchor):
    reference = request.get("workflow_action")
    if request["request_kind"] == "initial":
        return {}
    if anchor is None:
        # An order-linked library cannot be reclassified as a manual request.
        for item in library_plan_work(service, library):
            _, plan = _workflow(service, service._require(item["bench_item_euid"]))
            if plan is not None:
                raise PermissionError(
                    "Supplemental workflow demand requires its Plan integration"
                )
        return {}
    context, plan = _workflow(service, anchor)
    if plan is None:
        if reference is not None:
            raise PermissionError("The library has no adopted workflow for this action")
        return {}
    action = service.supplemental_action
    if reference is None or not action:
        raise PermissionError(
            "Supplemental workflow demand requires an Ekman authorization"
        )
    expected = {
        "euid": reference["euid"],
        "euid_spec_version": reference["target_euid_spec_version"],
        "tenant_id": plan["tenant_id"],
        "key": "supplemental-demand",
        "revision": reference["revision"],
        "target": "bloom.supplemental-demand",
        "kind": "work",
        "owner": "bloom",
        "status": "requested",
        "result": "requested",
        "outcome": "REQUEST",
        "plan_euid": plan["euid"],
        "test": properties(context)["atlas_test_euid"],
        "test_tenant_id": properties(context)["atlas_test_tenant_id"],
    }
    args = action.get("arguments")
    if (
        reference["tenant_id"] != plan["tenant_id"]
        or any(action.get(k) != v for k, v in expected.items())
        or not action.get("decision_euid")
        or not action.get("occurrence_euid")
        or request["plan_id"] != plan["euid"]
        or request["atlas_test_euid"] != expected["test"]
        or not isinstance(args, dict)
        or args.get("library_euid") != library.euid
        or args.get("platform") != PLATFORMS[request["platform"]]
        or args.get("evidence_kind") not in ("forecast", "measured")
        or not args.get("chronology_euid")
        or not args.get("viability_euid")
    ):
        raise PermissionError(
            "Ekman has not authorized this Test, Plan, platform and library"
        )

    original = fulfillment.single_edge(service._lineages_from_parent(anchor, ORIGINAL))
    if original is None:
        raise RevisionConflict("The library has no signed contribution")
    clock = service._require(args["chronology_euid"])
    run = fulfillment.single_edge(fulfillment.active_edges(service, clock, CLOCK))
    if run is None:
        raise RevisionConflict("The action needs the current observed chronology")
    lock_records(service.session, [library, run.child_instance])
    bench = BenchService(
        service.session,
        tenant_id=service.tenant_id,
        email=service.email,
        domain_code=service.domain_code,
        owner_repo_name=service.owner_repo_name,
    )
    recovery = bench.recovery_evidence(
        atlas_test_tenant_id=expected["test_tenant_id"],
        atlas_test_euid=expected["test"],
        source_material_euid=original.child_instance.euid,
        platform=request["platform"],
    )
    selected = recovery["selected"]
    if (
        selected is None
        or selected["library_euid"] != library.euid
        or selected["bench_item_euid"] != anchor.euid
        or selected["chronology_receipt_euid"] != clock.euid
        or selected["viability"]["receipt_euid"] != args["viability_euid"]
        or selected["viability"]["state"] != "usable"
        or (
            request.get("prior_run_euid")
            and request["prior_run_euid"] != selected["observed_run_euid"]
        )
    ):
        raise RevisionConflict(
            "The selected library or current owner evidence differs from this decision"
        )
    fulfillment.workflow_reference(
        service, service.receipt, reference, "requested_by_workflow_action"
    )
    service._edge(service.receipt, clock, "demand_run_chronology")
    service._edge(
        service.receipt,
        service._require(args["viability_euid"]),
        "demand_library_assessment",
    )
    return {"evidence_kind": args["evidence_kind"]}
