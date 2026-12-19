"""Index eligibility for individual libraries and the complete physical pool."""

from copy import deepcopy

from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records

from bloom_lims.domain.labware import (
    DERIVED,
    DESTRUCTION_STATES,
    FIXED_MEMBERSHIP,
    HOLD,
    labware_edge,
    properties,
)
from bloom_lims.domain.sequencing_indexes import effective_index


def is_sequencing_pool(obj):
    return (obj.category, obj.type) == ("material", "pool") and properties(obj).get(
        "platform"
    ) in {"ILMN", "ONT", "ULTIMA"}


def plate_for(service, well):
    parents = [
        e.parent_instance
        for e in service._lineages_to_child(well, FIXED_MEMBERSHIP)
        if e.parent_instance.type == "plate"
    ]
    if well.type != "well" or len(parents) != 1:
        raise ValueError(f"{well.euid} needs exactly one physical parent plate")
    return parents[0]


def stock_definition(service, plate, well, index):
    from bloom_lims.domain.index_stock import SOURCE, map_result

    maps = service._lineages_from_parent(plate, SOURCE)
    if not maps:
        return None  # Earlier, physically recorded index wells can carry their own evidence.
    if len(maps) != 1:
        raise ValueError("The index plate has conflicting stock maps")
    _, mapping = map_result(service, maps[0].child_instance.euid)
    pos = properties(well)["position"]
    address = pos["row"] + pos["column"]
    values = [r["sequencing_index"] for r in mapping["rows"] if r["well"] == address]
    if values != [index]:
        raise ValueError(
            f"Index reagent at {plate.euid} {address} differs from its immutable stock map"
        )
    return mapping["map_euid"]


def member(service, obj):
    if (obj.category, obj.type) != ("material", "library"):
        raise ValueError(f"{obj.euid} is not a physical library")

    def holder(record):
        edges = service._lineages_to_child(record, HOLD)
        if len(edges) != 1 or edges[0].parent_instance.type != "well":
            raise ValueError(f"{record.euid} needs exactly one fixed physical well")
        return edges[0].parent_instance

    library_well = holder(obj)
    library_plate = plate_for(service, library_well)
    links = service._lineages_to_child(obj, "indexed_with")
    if len(links) != 1:
        raise ValueError(
            f"{obj.euid} needs exactly one physically applied index reagent"
        )
    edge = links[0]
    reagent = edge.parent_instance
    platform = properties(obj).get("platform")
    if reagent.type != "reagent" or properties(reagent).get("platform") != platform:
        raise ValueError(
            f"{obj.euid} and its applied index reagent have incompatible platforms"
        )
    stock_well = holder(reagent)
    stock_plate = plate_for(service, stock_well)
    source_edges = [
        e
        for e in service._lineages_to_child(library_well, "index_source_well")
        if e.parent_instance_uid == stock_well.uid
    ]
    if len(source_edges) != 1:
        raise ValueError(
            f"{obj.euid} lacks an unambiguous actual stock-to-library well assignment"
        )
    index = properties(reagent).get("sequencing_index")
    applied = labware_edge(edge)
    if "sequencing_index" in applied and applied["sequencing_index"] != index:
        raise ValueError(f"{obj.euid} has conflicting index evidence after application")
    profile, sequences, label = effective_index(platform, index)
    return {
        "library_euid": obj.euid,
        "library_revision": obj.record_revision,
        "platform": platform,
        "library_well_euid": library_well.euid,
        "library_plate_euid": library_plate.euid,
        "stock_plate_euid": stock_plate.euid,
        "stock_well_euid": stock_well.euid,
        "reagent_euid": reagent.euid,
        "sequencing_index": index,
        "profile": profile,
        "effective_sequences": list(sequences),
        "effective_label": label,
        "reagent_revision": reagent.record_revision,
        "index_edge_revision": edge.record_revision,
        "map_euid": stock_definition(service, stock_plate, stock_well, index),
        "index_edge_euid": edge.euid,
        "index_operation_key": applied.get("operation_id"),
        "index_receipt_euid": applied.get("operation_receipt_euid"),
    }


def is_control(service, obj):
    pending, seen = [obj], set()
    while pending:
        portion = pending.pop()
        if portion.uid in seen:
            continue
        seen.add(portion.uid)
        if portion.category == "material" and portion.type == "control":
            return True
        pending.extend(
            edge.parent_instance
            for edge in service._lineages_to_child(portion, DERIVED)
        )
    return False


def assess_members(service, platform, portions, *, prior=None):
    members, issues = {}, []

    def visit(obj, ancestors, origin, occurrence, source_well, as_of=None):
        if obj.uid in ancestors:
            raise ValueError("A physical pool has circular material ancestry")
        if is_sequencing_pool(obj):
            from bloom_lims.domain.pool_history import parent_edges_at

            links, unknown = parent_edges_at(service, obj, as_of)
            for key in unknown:
                issues.append(
                    {
                        "code": "historical_membership_unknown",
                        "message": "The previous membership is unresolved",
                        "edge_euid": key,
                    }
                )
            if not links:
                issues.append(
                    {
                        "code": "pool_members_unresolved",
                        "message": f"{obj.euid} has no proved contributions",
                        "pool_euid": obj.euid,
                    }
                )
            for e in links:
                visit(
                    e.parent_instance,
                    ancestors | {obj.uid},
                    origin,
                    occurrence + "/" + e.euid,
                    None,
                    e.created_dt,
                )
            return
        if obj.euid not in members:
            kind = "library" if obj.type == "library" else "nonsequencing_material"
            try:
                row = member(service, obj)
            except ValueError as exc:
                issues.append(
                    {
                        "code": "index_assignment_unresolved",
                        "message": str(exc),
                        "library_euids": [obj.euid],
                    }
                )
                row = {
                    "library_euid": obj.euid,
                    "library_revision": obj.record_revision,
                    "platform": properties(obj).get("platform"),
                    "sequencing_index": None,
                    "effective_sequences": [],
                    "effective_label": None,
                    "profile": None,
                }
            if is_control(service, obj):
                kind = (
                    "indexed_control"
                    if row.get("index_edge_euid")
                    else "unindexed_control"
                )
            if properties(obj).get("platform") != platform:
                issues.append(
                    {
                        "code": "platform_mismatch",
                        "message": f"{obj.euid} belongs to a different platform",
                        "library_euids": [obj.euid],
                    }
                )
            members[obj.euid] = {
                **row,
                "material_euid": obj.euid,
                "member_kind": kind,
                "demux_scope": "physical_pool",
                "contributions": [],
            }
        row = members[obj.euid]
        row["contributions"].append(
            {
                "material_euid": obj.euid,
                "source_well_euid": source_well or row.get("library_well_euid"),
                "origin": origin,
                "source_kind": origin,
                "occurrence_id": occurrence,
            }
        )

    if prior is not None:
        from bloom_lims.domain.pool_history import qualified_membership

        saved = qualified_membership(service, prior)
        if saved:
            # An already transferred library can be moved or its source plate
            # discarded. Its identity at the physical contribution stays valid.
            for original in saved[1]["members"]:
                previous = deepcopy(original)
                previous.pop("operational_use", None)
                for contribution in previous["contributions"]:
                    contribution.update(origin="existing", source_kind="existing")
                members[previous["library_euid"]] = previous
        else:
            visit(prior, set(), "existing", prior.euid, None)
    for i, obj in enumerate(sorted(portions, key=lambda item: item.euid)):
        visit(obj, set(), "incoming", obj.euid + ":" + str(i), None)
    return {
        "ready": bool(members) and not issues,
        "platform": platform,
        "members": [members[k] for k in sorted(members)],
        "issues": issues,
    }


def reject_issues(projection):
    if not projection["ready"]:
        from json import dumps

        raise ValueError(
            "Cannot pool these libraries: "
            + dumps(projection["issues"], separators=(",", ":"))
        )


def selection(service, req, *, writing=False):
    platform = req["platform"]
    dest = service._holder(req["destination_tube_euid"])
    if dest.type != "tube":
        raise ValueError("The physical pool destination must be a tube")
    ids = req["source_well_euids"]
    holders = [service._holder(euid) for euid in ids]
    if any(src.type != "well" for src in holders):
        raise ValueError("Select fixed wells on the source library plates")
    if writing:
        lock_records(service.session, [dest, *holders])
    if (dest.bstatus or "").strip().lower() in DESTRUCTION_STATES:
        raise ValueError("The selected physical tube has been disposed")
    contents = service._lineages_from_parent(dest, HOLD)
    prior = contents[0].child_instance if len(contents) == 1 else None
    if len(contents) > 1:
        raise ValueError("The selected pool tube has ambiguous occupancy")
    if (prior.euid if prior else None) != req.get("prior_pool_euid"):
        raise RevisionConflict(
            "Destination occupancy differs from the selected pool. Refresh the pool selection."
        )
    if prior:
        if (
            not is_sequencing_pool(prior)
            or properties(prior).get("platform") != platform
        ):
            raise ValueError("The destination is not a pool of the selected platform")
        if writing:
            lock_records(service.session, [prior])
        if prior.record_revision != req.get("expected_pool_revision"):
            raise RevisionConflict(
                "The pool membership changed. Refresh the full pool and select its current revision."
            )
    portions, empty = [], []
    for h in holders:
        occupied = service._lineages_from_parent(h, HOLD)
        if len(occupied) != 1:
            empty.append(
                {
                    "code": "well_content_unresolved",
                    "message": f"Select an occupied, unambiguous library well: {h.euid}",
                    "library_well_euid": h.euid,
                    "library_euids": [],
                }
            )
        else:
            portions.append(occupied[0].child_instance)
    facts = assess_members(service, platform, portions, prior=prior)
    from bloom_lims.domain.forecast_scope import check_selection

    check_selection(service, req, dest, prior, facts["members"])
    facts["issues"].extend(empty)
    facts.update(
        ready=facts["ready"] and not empty,
        destination_tube_euid=dest.euid,
        pool_euid=prior.euid if prior else None,
        pool_revision=prior.record_revision if prior else None,
    )
    return facts, dest, prior, holders, portions


def compose(service, req):
    facts, dest, prior, holders, portions = selection(service, req, writing=True)
    reject_issues(facts)
    from bloom_lims.domain.pool_policy import admission

    accepted = admission(service, req, facts, holders)
    from bloom_lims.domain.pooling_queue import authorize_selection, finish

    demands = authorize_selection(service, req, portions)
    releases = [service.transfer_release(obj) for obj in portions]
    if prior is None:
        pool = service._make(
            "material/pool/" + req["platform"].lower() + "-library/2.1", req["name"]
        )
        service._own(dest, pool)
    else:
        pool = prior
        if portions:
            update = deepcopy(pool.json_addl or {})
            props = update.setdefault("properties", {})
            props["pool_membership_revision"] = (
                props.get("pool_membership_revision", 1) + 1
            )
            apply_guarded_fields(
                service.session,
                pool,
                {"json_addl": update},
                expected_revision=req["expected_pool_revision"],
            )
    contributions = []
    for portion, holder, release in zip(portions, holders, releases):
        # These are distinct observations. Missing actuals stay unknown even
        # when the authorized proposal specified a quantity for this well.
        amounts = {
            "proposed_amount": req.get("proposed_amounts", {}).get(holder.euid),
            "actual_amount": req.get("actual_amounts", {}).get(holder.euid),
        }
        edge = service._edge(
            portion, pool, DERIVED, source_well_euid=holder.euid, **amounts
        )
        contributions.append(
            {
                **amounts,
                "library_euid": portion.euid,
                "source_well_euid": holder.euid,
                "membership_edge_euid": edge.euid,
                "recorded_at": edge.created_dt.isoformat(),
            }
        )
        service._link_once(service.receipt, holder, "pool_input_well")
        service._link_once(holder, dest, "pooling_source_container")
        service._edge(portion, service.receipt, "library_contribution")
        if release is not None:
            service._link_once(release, pool, "released_by_qc")
    service._edge(service.receipt, pool, "contributes_to_pool")
    if req.get("pilot_workset_euid"):
        from bloom_lims.domain.forecast_scope import POOL_WORKSET

        service._link_once(service.workset, pool, POOL_WORKSET)
    finish(service, demands)
    return {
        **facts,
        **accepted,
        "pool_euid": pool.euid,
        "pool_revision": pool.record_revision,
        "contributions": contributions,
        "pooling_demand_euids": [d.euid for d in demands],
        "purpose": req.get("purpose"),
        **(
            {k: req[k] for k in ("work_scope", "pilot_workset_euid")}
            if req.get("pilot_workset_euid")
            else {}
        ),
        "contributed_library_euids": [obj.euid for obj in portions],
    }
