"""Map an observed physical identifier to current work without assigning it."""

from collections import Counter

from daylily_tapdb.external_references import (
    ExternalIdentifierTarget,
    ExternalReferenceService,
)
from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from sqlalchemy import select
from sqlalchemy.orm import aliased

from bloom_lims.domain import bench_allocation
from bloom_lims.domain.labware import FIXED_MEMBERSHIP, HOLD, PLACEMENT, properties

SCAN = "record_batch_scan"
TARGET = "bench_scan_target"
ROSTER_SCAN = "bench_batch_scan"
OBSERVATION_SCAN = "bench_observation_scan"


def _scope(service, model):
    return (*service._scope(model), model.is_deleted.is_(False))


def _resolve(service, request):
    """Use an exact tenant label or exact EUID. Never use names or prefix matching."""
    euid = request["scanned_euid"]
    if request["scanned_identifier"] is not None:
        target = ExternalIdentifierTarget(
            **request["scanned_identifier"], scope="tenant", tenant_id=service.tenant_id
        )
        result = ExternalReferenceService(service.session).find_sources(
            target, relationship_type="physical_identifier", limit=2
        )
        matches = {row["source"]["euid"] for row in result["items"]}
        if result["page"]["next_cursor"] or len(matches) > 1:
            return None, "ambiguous"
        if not matches:
            return None, "mismatch"
        (euid,) = matches
    model = generic_instance
    target = service.session.scalar(
        select(model).where(*_scope(service, model), model.euid == euid)
    )
    if (
        target is None
        or target.category != "container"
        or target.type not in {"tube", "well", "flowcell", "bottle", "rack", "plate"}
    ):
        return None, "mismatch"
    if properties(target).get("atlas_plate_disposition") not in {None, "accepted"}:
        return None, "mismatch"
    return target, "matched"


def _holders(service, target):
    """Read a rack or plate in one scoped query, including only current placements."""
    if target.type not in {"rack", "plate"}:
        return [(target, None, properties(target).get("position"))]
    fixed, position = generic_instance_lineage, generic_instance
    conditions = [
        *_scope(service, fixed),
        *_scope(service, position),
        fixed.parent_instance_uid == target.uid,
        fixed.relationship_type == FIXED_MEMBERSHIP,
        fixed.child_instance_uid == position.uid,
    ]
    if target.type == "plate":
        wells = service.session.execute(
            select(position, fixed.euid).where(*conditions, position.type == "well")
        )
        return [(well, edge, properties(well)["position"]) for well, edge in wells]
    placed, holder = aliased(generic_instance_lineage), aliased(generic_instance)
    placements = service.session.execute(
        select(holder, placed.euid, position).where(
            *conditions,
            *_scope(service, placed),
            *_scope(service, holder),
            position.type == "rack-slot",
            placed.parent_instance_uid == position.uid,
            placed.relationship_type == PLACEMENT,
            placed.json_addl["properties"]["labware"]["state"].as_string() == "active",
            placed.child_instance_uid == holder.uid,
            holder.type == "tube",
        )
    )
    return [
        (tube, edge, properties(slot).get("position"))
        for tube, edge, slot in placements
    ]


def _work(service, holders, request):
    """Find current source portions and linked bench items without reading an entire queue."""
    from bloom_lims.domain.bench import SOURCE

    owns, source = generic_instance_lineage, aliased(generic_instance_lineage)
    portion, item = generic_instance, aliased(generic_instance)
    facts = item.json_addl["properties"]
    conditions = [
        *_scope(service, owns),
        *_scope(service, portion),
        *_scope(service, source),
        *_scope(service, item),
        owns.parent_instance_uid.in_([holder.uid for holder, _, _ in holders]),
        owns.relationship_type == HOLD,
        owns.child_instance_uid == portion.uid,
        source.child_instance_uid == portion.uid,
        source.relationship_type == SOURCE,
        source.parent_instance_uid == item.uid,
        item.template_uid == service.template(bench_allocation.ITEM).uid,
        facts["atlas_plate_disposition"].as_string().is_distinct_from("failed"),
        facts["stage"].as_string() == request["stage"],
    ]
    for key in ("platform", "state"):
        if request[key] is not None:
            conditions.append(facts[key].as_string() == request[key])
    rows = service.session.execute(
        select(owns.parent_instance_uid, owns.euid, portion.euid, item)
        .where(*conditions)
        .order_by(item.euid)
    )
    found = {}
    for holder_uid, placement, material, task in rows:
        values = properties(task)
        found.setdefault(holder_uid, []).append(
            {
                "item_euid": task.euid,
                "source_material_euid": material,
                "placement_lineage_euid": placement,
                "state": values["state"],
                "platform": values.get("platform"),
                "atlas_test_euid": values.get("atlas_test_euid"),
            }
        )
    return found


def resolve(service, request, *, record=False):
    target, status = _resolve(service, request)
    result = {
        "stage": request["stage"],
        "scanned_euid": request["scanned_euid"],
        "scanned_identifier": request["scanned_identifier"],
        "platform": request["platform"],
        "state": request["state"],
        "status": status,
        "target_euid": target.euid if target else None,
        "rows": [],
    }
    if target is None:
        return result
    if record:
        service._edge(service.receipt, target, TARGET)
    holders = _holders(service, target)
    by_holder = _work(service, holders, request) if holders else {}
    occurrences = Counter(holder.uid for holder, _, _ in holders)
    for holder, placement, address in holders:
        choices = by_holder.get(holder.uid, [])
        ambiguous = occurrences[holder.uid] > 1 or len(choices) > 1
        result["rows"].append(
            {
                "holder_euid": holder.euid,
                "position": address,
                "position_lineage_euid": placement,
                "status": "ambiguous"
                if ambiguous
                else "matched"
                if choices
                else "mismatch",
                "candidates": choices,
            }
        )
    result["rows"].sort(
        key=lambda row: (
            (row["position"] or {}).get("row", ""),
            (row["position"] or {}).get("column", ""),
            row["holder_euid"],
        )
    )
    states = {row["status"] for row in result["rows"]}
    if "ambiguous" in states:
        result["status"] = "ambiguous"
    elif not states or "mismatch" in states:
        result["status"] = "mismatch"
    return result


def attribution(scan, item_euid, source, location):
    """Keep a signed selection distinct from a scan of missing or moved material."""
    snapshot = properties(scan)["result"]
    rows = [
        row
        for row in snapshot["rows"]
        for match in row["candidates"]
        if match["item_euid"] == item_euid
        and match["source_material_euid"] == source.euid
        and row["holder_euid"] == location["holder_euid"]
        and match["placement_lineage_euid"] == location["placement_lineage_euid"]
        and (
            row["position_lineage_euid"] is None
            or row["position_lineage_euid"] == location["position_lineage_euid"]
        )
    ]
    if len(rows) == 1:
        status = rows[0]["status"]
    elif rows or (not snapshot["rows"] and snapshot["status"] == "ambiguous"):
        status = "ambiguous"
    else:
        status = "mismatch"
    return {
        "receipt_euid": scan.euid,
        "status": status,
        "observed_at": snapshot["observed_at"],
        "scanned_euid": snapshot["scanned_euid"],
        "scanned_identifier": snapshot["scanned_identifier"],
    }
