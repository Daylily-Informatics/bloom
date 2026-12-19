"""Measured usable quantity and full-portion storage transfers, anchored to Bloom lineage."""

from copy import deepcopy
from decimal import Decimal

from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records

from bloom_lims.domain.bench_allocation import update_state
from bloom_lims.domain.bench_fulfillment import incoming_active, single_edge
from bloom_lims.domain.labware import properties

AMOUNT = "usable_amount_record"
STORAGE_PORTION = "full_gdna_storage_transfer"


def measured(service, portion):
    edge = single_edge(incoming_active(service, portion, AMOUNT))
    if not edge:
        return None
    data = properties(edge)["labware"]
    return {
        "value": data.get("value"),
        "unit": data.get("unit"),
        "state": data["quantity_state"],
        "recorded_at": edge.created_dt.isoformat(),
        "receipt_euid": edge.parent_instance.euid,
        "method": data["measurement_method"],
    }


def set_amount(service, portion, value, unit, method):
    lock_records(service.session, [portion])
    old = single_edge(incoming_active(service, portion, AMOUNT))
    edge = service._edge(
        service.receipt,
        portion,
        AMOUNT,
        quantity_state="unknown" if value is None else "measured",
        value=value,
        unit=unit,
        measurement_method=method,
    )
    service._close_placement(old, edge)
    update_state(
        service,
        portion,
        inventory_quantity_revision=properties(portion).get(
            "inventory_quantity_revision", 0
        )
        + 1,
    )


def origin_portion(service, portion):
    visited = set()
    while portion.uid not in visited:
        visited.add(portion.uid)
        edges = service._lineages_to_child(portion, STORAGE_PORTION)
        previous = single_edge(edges)
        if previous is None:
            return portion
        portion = previous.parent_instance
    raise RevisionConflict("Storage lineage has a cycle")


def current_portion(service, source):
    visited = set()
    while source.uid not in visited:
        visited.add(source.uid)
        edge = single_edge(service._lineages_from_parent(source, STORAGE_PORTION))
        if edge is None:
            return source
        source = edge.child_instance
    raise RevisionConflict("Storage lineage has a cycle")


def native_transfer(service, sources, target, request):
    """A transfer makes the previous measurement stale unless consumption is specified."""
    usage = request.get("consumed_quantity")
    if usage and len(sources) != 1:
        raise ValueError(
            "One consumed quantity can describe exactly one source portion"
        )
    for source in sources:
        if service._lineages_from_parent(source, STORAGE_PORTION):
            raise RevisionConflict(
                "The entire portion was transferred to a storage tube"
            )
        amount = measured(service, source)
        if amount and amount["state"] == "measured" and amount["value"] == 0:
            raise RevisionConflict("The measured source portion is exhausted")
        if usage:
            if (
                not amount
                or amount["state"] != "measured"
                or amount["unit"] != usage["unit"]
            ):
                raise ValueError(
                    "Record a source measurement in the consumption unit first"
                )
            if usage["value"] <= 0 or usage["value"] > amount["value"]:
                raise ValueError(
                    "Consumption must be positive and within the measured amount"
                )
            remaining = float(
                Decimal(str(amount["value"])) - Decimal(str(usage["value"]))
            )
            set_amount(
                service,
                source,
                remaining,
                amount["unit"],
                "measured balance after transfer",
            )
        elif amount:
            set_amount(
                service,
                source,
                None,
                amount["unit"],
                "unmeasured remainder after transfer",
            )


def store_entire_amount(service, old, new, amount):
    # The native transfer marked the old measurement stale. Finish both inventory
    # balances in the same transaction as placement and the full-transfer edge.
    edges = incoming_active(service, old, AMOUNT)
    previous = single_edge(edges)
    if previous and previous.parent_instance_uid == service.receipt.uid:
        data = deepcopy(previous.json_addl)
        data["properties"]["labware"].update(
            quantity_state="measured",
            value=0,
            unit=amount["unit"],
            measurement_method="entire portion stored",
        )
        apply_guarded_fields(
            service.session,
            previous,
            {"json_addl": data},
            expected_revision=previous.record_revision,
        )
    else:
        set_amount(service, old, 0, amount["unit"], "entire portion stored")
    set_amount(
        service,
        new,
        amount["value"],
        amount["unit"],
        "entire measured portion transferred",
    )
    service._edge(old, new, STORAGE_PORTION)


def require_measured(service, portion, receipt):
    amount = measured(service, portion)
    if not amount or amount["state"] != "measured" or amount["receipt_euid"] != receipt:
        raise RevisionConflict(
            "Measure the actual usable amount and review its current receipt"
        )
    return amount
