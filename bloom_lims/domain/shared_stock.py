"""Typed receipts for actual uses of a plate prepared by an independent workflow."""

from daylily_tapdb.external_references import ExternalReferenceService
from daylily_tapdb.revisions import RevisionConflict

from bloom_lims.domain import bench_fulfillment as fulfillment
from bloom_lims.domain.atlas_verification_reference import ORDER_TEST_KIND
from bloom_lims.domain.forecast_scope import library_plan_work
from bloom_lims.domain.labware import (
    OPERATION_OUTPUT,
    RECEIPT_TEMPLATE,
    identity,
    properties,
)
from bloom_lims.domain.workflow_evidence import bloom_reference


def _target(service, obj, relation, authority, owner, kind):
    references = ExternalReferenceService(service.session).list_for_source(
        obj,
        relationship_type=relation,
        assertion_authority=authority,
        limit=2,
    )["items"]
    if len(references) != 1:
        raise RevisionConflict(f"Resolve the {relation} owner binding")
    target = references[0]
    if target["target_service_id"] != owner or target["target_object_kind"] != kind:
        raise RevisionConflict(f"Incorrect owner for {relation}")
    return {
        "tenant_id": str(target["target_tenant_id"]),
        "euid": target["target_object_euid"],
    }


def _plan(service, obj, relation, plan):
    target = _target(service, obj, relation, "bloom.workflow/v1", "ekman", "plan")
    if not plan or any(plan[key] != value for key, value in target.items()):
        raise RevisionConflict("Plan binding differs from the owner receipt")
    return plan


def _preparation(service, plate):
    edges = [
        edge
        for edge in service._lineages_to_child(plate, OPERATION_OUTPUT)
        if properties(edge.parent_instance).get("command", {}).get("method")
        == "make_index_stock"
    ]
    edge = fulfillment.single_edge(edges)
    if edge is None:
        return None
    receipt = edge.parent_instance
    plan = properties(receipt)["command"]["request"].get("preparation_plan")
    if plan is None:
        return None
    return receipt, _plan(service, plate, "prepared_by_plan", plan)


def _consumption(service, context):
    if properties(context).get("state") != "adopted":
        raise RevisionConflict("The signed fulfillment has no adopted Plan")
    plan = _plan(
        service,
        context,
        "bench_workflow_plan",
        fulfillment.adopted_workflow(service, context),
    )
    test = _target(
        service, context, "bench_test", "bloom.bench/v1", "atlas", ORDER_TEST_KIND
    )
    return plan, test


def _proof(plate, well, library, use, assignment, preparation, consumer, test):
    receipt, plan = preparation
    return {
        "stock": bloom_reference(plate, "index-stock-plate", receipt.euid),
        "use": bloom_reference(use, "stock-use", assignment.euid),
        "test": test,
        "preparation_plan": plan,
        "consumer_plan": consumer,
        "consumer_plan_id": consumer["euid"],
        "library_euid": library.euid,
        "stock_well_euid": well.euid,
        "preparation_receipt_euid": receipt.euid,
        "assignment_receipt_euid": assignment.euid,
    }


def record_use(service, plate, well, library):
    preparation = _preparation(service, plate)
    if preparation is None:
        return None
    work = library_plan_work(service, library)
    if len(work) != 1:
        raise RevisionConflict(
            "A shared assignment requires one completed ordered library preparation"
        )
    item = service._require(work[0]["bench_item_euid"])
    context = fulfillment.context_for(service, item)
    if context is None or fulfillment.signed_review(service, item) is None:
        raise RevisionConflict("No signed consuming Test for this library")
    consumer, test = _consumption(service, context)
    if (
        consumer["euid"] != work[0]["plan_id"]
        or test["euid"] != work[0]["atlas_test_euid"]
    ):
        raise RevisionConflict(
            "The consuming Plan or Test differs from the library owner"
        )
    receipt = service._make(
        RECEIPT_TEMPLATE,
        "Actual shared stock use",
        {"state": "complete", "command": {"method": "stock_use", "request": {}}},
    )
    # The containing command emits a distinct operation_output edge to each use.
    service._edge(receipt, plate, "consumed_stock_plate")
    service._edge(receipt, well, "consumed_stock_well")
    service._edge(receipt, library, "indexed_library")
    service._edge(receipt, context, "indexed_for_fulfillment")
    service._edge(receipt, item, "indexed_preparation_work")
    return _proof(
        plate, well, library, receipt, service.receipt, preparation, consumer, test
    )


def use_evidence(service, euid):
    receipt = service._require(euid)
    if (
        identity(receipt)["template_code"] != RECEIPT_TEMPLATE
        or properties(receipt).get("command", {}).get("method") != "stock_use"
    ):
        raise LookupError("Select a Bloom shared stock use")

    def child(relation):
        edge = fulfillment.single_edge(service._lineages_from_parent(receipt, relation))
        if edge is None:
            raise RevisionConflict(f"Missing shared stock lineage for {relation}")
        return service._require(edge.child_instance.euid)

    assignment = fulfillment.parent(service, receipt, OPERATION_OUTPUT)
    if (
        assignment is None
        or properties(assignment)["state"] != "complete"
        or properties(assignment)["command"]["method"]
        not in {"associate_index", "assign_stock_indexes"}
    ):
        raise RevisionConflict("The stock use is missing its assignment receipt")
    plate = child("consumed_stock_plate")
    preparation = _preparation(service, plate)
    if preparation is None:
        raise RevisionConflict("The stock use is missing its preparation")
    consumer, test = _consumption(service, child("indexed_for_fulfillment"))
    return _proof(
        plate,
        child("consumed_stock_well"),
        child("indexed_library"),
        receipt,
        assignment,
        preparation,
        consumer,
        test,
    )
