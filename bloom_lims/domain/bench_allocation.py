"""The native allocation identity serializes claims against one physical portion."""

from copy import deepcopy

from daylily_tapdb.factory import IdentityClaimOutcome, IdentityScope
from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records
from sqlalchemy import select

from bloom_lims.domain.labware import DERIVED, OPERATION_OUTPUT, properties

ALLOCATION = "data/bench-work/allocation/2.1"
ITEM = "data/bench-work/item/2.1"
CURRENT_ITEM = "bench_allocation_assignment"
POOL_CLAIM = "pooling_allocation_assignment"


def update_state(service, obj, **fields):
    data = deepcopy(obj.json_addl or {})
    data.setdefault("properties", {}).update(fields)
    apply_guarded_fields(
        service.session, obj, {"json_addl": data}, expected_revision=obj.record_revision
    )


def allocation_for(service, portion):
    key = "bloom.bench.allocation/v1:" + portion.euid
    return service.session.scalar(
        select(generic_instance).where(
            *service._scope(generic_instance),
            generic_instance.identity_key == key,
            generic_instance.is_deleted.is_(False),
        )
    )


def _locked_allocation(service, portion, *, bench_output=False):
    key = "bloom.bench.allocation/v1:" + portion.euid
    claim = service.factory.claim_instance_by_identity(
        service.session,
        template_code=ALLOCATION,
        identity_key=key,
        name="Bench portion allocation",
        scope=IdentityScope.TENANT,
        tenant_id=service.tenant_id,
        create_children=False,
        properties={"state": "available"},
        command_evidence={
            "contract": "bloom.bench.allocation/v1",
            "portion": portion.euid,
        },
    )
    alloc = claim.instance
    if claim.outcome != IdentityClaimOutcome.EXISTING:
        # A pooling assignment points to its claim receipt, and a library
        # contribution points to its use receipt. Avoid the reverse output
        # edge back to this internal allocation in either case.
        if bench_output:
            service.created_objects.append(alloc)
        service._edge(alloc, portion, "bench_allocated_portion")
    lock_records(service.session, [alloc])
    return alloc


def assign(service, portion, item, *, pooling=False):
    alloc = _locked_allocation(service, portion, bench_output=not pooling)
    active = active_item(service, alloc)
    if active:
        owner = (
            "pooling request"
            if active.relationship_type == POOL_CLAIM
            else "bench item"
        )
        raise RevisionConflict(f"This portion is already reserved by a {owner}")
    service._edge(alloc, item, POOL_CLAIM if pooling else CURRENT_ITEM)
    update_state(service, alloc, state="reserved")
    return alloc


def active_item(service, allocation):
    if allocation is None or properties(allocation).get("state") != "reserved":
        return None
    links = [
        e
        for relation in (CURRENT_ITEM, POOL_CLAIM)
        for e in service._lineages_from_parent(allocation, relation)
        if (properties(e).get("labware") or {}).get("state") == "active"
    ]
    if len(links) != 1:
        raise RevisionConflict(
            "The active portion allocation has ambiguous assignment history"
        )
    return links[0]


def reservation_view(allocation, active):
    if active is None:
        return None
    owner = active.child_instance
    if active.relationship_type == POOL_CLAIM:
        result = properties(owner)["result"]
        return {
            "kind": "pooling",
            "allocation_euid": allocation.euid,
            "item_euid": None,
            "claim_euid": owner.euid,
            "demand_euid": result["demand_euid"],
            "assigned_to": result["operator"],
        }
    return {
        "kind": "bench",
        "allocation_euid": allocation.euid,
        "item_euid": owner.euid,
        "claim_euid": active.euid,
        "assigned_to": properties(owner).get("assigned_to"),
    }


def _close(service, allocation, edge):
    data = deepcopy(edge.json_addl)
    data["properties"]["labware"].update(
        state="released", closed_by_operation_id=service.operation_id
    )
    apply_guarded_fields(
        service.session,
        edge,
        {"json_addl": data},
        expected_revision=edge.record_revision,
    )
    update_state(service, allocation, state="available")


def free(service, allocation, item):
    if allocation is None:
        raise RevisionConflict("Missing portion allocation. Reconcile the claim first.")
    lock_records(service.session, [allocation])
    edge = active_item(service, allocation)
    if edge is None or edge.child_instance_uid != item.uid:
        raise RevisionConflict("This portion is no longer assigned to this item")
    _close(service, allocation, edge)


def _require_assignment(service, portion, link, item_euid, claim_euid):
    if (
        link is None
        or link.relationship_type != CURRENT_ITEM
        or link.euid != claim_euid
        or link.child_instance.euid != item_euid
        or properties(link.child_instance).get("assigned_principal")
        != service.bench_actor_id
    ):
        raise RevisionConflict(
            "The bench reservation changed or belongs to another bench item or operator"
        )
    location = service._location(portion)
    if service._location_token(location) != properties(link.child_instance).get(
        "claimed_location"
    ):
        raise RevisionConflict("The claimed source moved before the physical transfer")


def _require_intermediate_assignment(service, intermediate, item_euid, claim_euid):
    """A two-leg pick uses its first receipt and the still-held original source."""
    sources = service._lineages_to_child(intermediate, DERIVED)
    outputs = service._lineages_to_child(intermediate, OPERATION_OUTPUT)
    if len(sources) != 1 or len(outputs) != 1:
        raise RevisionConflict("The intermediate lacks a unique source and receipt")
    command = properties(outputs[0].parent_instance).get("command", {})
    first = command.get("request", {})
    if (
        command.get("method") != "transfer"
        or first.get("kind") != "transfer"
        or first.get("bench_item_euid") != item_euid
        or first.get("bench_claim_euid") != claim_euid
    ):
        raise RevisionConflict(
            "The intermediate belongs to a different bench assignment"
        )
    original = sources[0].parent_instance
    alloc = allocation_for(service, original)
    if alloc is None:
        raise RevisionConflict("The original bench allocation is missing")
    lock_records(service.session, [alloc])
    _require_assignment(
        service, original, active_item(service, alloc), item_euid, claim_euid
    )


def authorize_transfer(
    service,
    portions,
    bench_item_euid,
    *,
    bench_claim_euid=None,
    transfer_kind=None,
    pooling_claims=None,
):
    """Consume verified pooling claims in the transaction that records the use."""
    pending = dict(pooling_claims or {})
    bench_matched = False
    for portion in sorted(portions, key=lambda obj: obj.euid):
        if portion.type == "library" and portion.uid not in pending:
            # Direct observations can be the first operation on a library.
            # An absent-row lookup would race the first competing assignment.
            alloc = _locked_allocation(service, portion)
        else:
            alloc = allocation_for(service, portion)
            if alloc is None:
                continue
            lock_records(service.session, [alloc])
        link = active_item(service, alloc)
        if link is None:
            if portion.type == "library" and portion.uid not in pending:
                # Advance the same native revision for concurrent unclaimed
                # writes. The observation creates no outstanding reservation.
                update_state(service, alloc, last_use_operation_id=service.operation_id)
            continue
        item = link.child_instance
        if link.relationship_type == POOL_CLAIM:
            if pending.pop(portion.uid, None) != item.uid:
                raise RevisionConflict(
                    "This portion is reserved by another pooling request. "
                    "Select its exact claim or have its owner release it."
                )
            _close(service, alloc, link)
            continue
        _require_assignment(service, portion, link, bench_item_euid, bench_claim_euid)
        bench_matched = True
    if bench_item_euid and not bench_matched:
        if transfer_kind != "extraction" or len(portions) != 1:
            raise RevisionConflict(
                "This transfer has no matching active bench assignment"
            )
        _require_intermediate_assignment(
            service, portions[0], bench_item_euid, bench_claim_euid
        )
    if pending:
        raise RevisionConflict(
            "A pooling claim has no matching physical reservation. Reconcile the claim."
        )
