"""Authenticated, tenant-owned selections made in the ordinary physical workbench."""

from copy import deepcopy

from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records

from bloom_lims.domain import forecast_scope
from bloom_lims.domain.index_stock import locate_stock, map_result
from bloom_lims.domain.labware import DERIVED, identity, properties
from bloom_lims.domain.pool_policy import record

CONTEXT = "data/bench-work/plan-context/2.1"
METHODS = {
    "stock_map_operation_key": "register_index_map",
    "stock_copy_operation_key": "make_index_stock",
    "stock_assignment_operation_key": "assign_stock_indexes",
    "pool_commit_operation_key": "compose_library_pool",
    "draw_operation_key": "record_pool_draw",
    "ont_qc_scope_operation_key": "record_pool_scope",
    "ont_qc_observed_operation_key": "reconcile_pool_scope",
}


def create(service, req):
    kind, stage = req["context_kind"], req["stage"]
    work_scope = req.get("work_scope", forecast_scope.ORDINARY)
    workset = forecast_scope.selected_workset(
        service, work_scope, req.get("pilot_workset_euid")
    )
    if req["activity_key"] == "ontReferenceScreen" and (
        not workset
        or (kind, stage, req["platform"]) != ("test", "draw", "ONT")
        or not req.get("pooling_demand_euid")
    ):
        raise ValueError(
            "An archival screening reference needs this Test’s ONT screening demand in a TESTING workset"
        )
    anchor = None
    if kind == "test":
        if not req.get("bench_item_euid") or not req.get("atlas_test_euid"):
            raise ValueError(
                "A per-Test context requires its Atlas Test and native Plan bench work item"
            )
        anchor = service._require(req["bench_item_euid"])
        data = properties(anchor)
        if (
            identity(anchor)["template_code"] != "data/bench-work/item/2.1"
            or data.get("origin") != "plan"
            or data.get("plan_id") != req["plan_id"]
            or data.get("atlas_test_euid") != req["atlas_test_euid"]
            or data.get("platform") not in (None, req["platform"])
        ):
            raise PermissionError(
                "The supplied work item does not belong to this Plan, Test and platform"
            )
    elif (
        req.get("bench_item_euid")
        or req.get("atlas_test_euid")
        or (kind, stage) not in {("inventory", "stock"), ("batch", "pool")}
    ):
        raise ValueError(
            "Inventory stock and batch pool contexts have no single physical Test anchor"
        )
    demand = None
    if req.get("pooling_demand_euid"):
        from bloom_lims.domain.pooling_queue import load

        demand, facts = load(service, req["pooling_demand_euid"])
        forecast_scope.require_audience(
            facts, work_scope, req.get("pilot_workset_euid")
        )
        if (
            kind != "test"
            or stage not in {"pool", "draw"}
            or any(
                facts.get(k) != req[k]
                for k in ("plan_id", "atlas_test_euid", "bench_item_euid", "platform")
            )
        ):
            raise ValueError(
                "This request must belong to the selected Test, completed library work and Plan"
            )
    if workset and anchor and not demand:
        completions = service._lineages_from_parent(anchor, "bench_finished_by_command")
        output = (
            properties(completions[0].child_instance)
            .get("result", {})
            .get("material", {})
            if len(completions) == 1
            else {}
        )
        if not forecast_scope.direct_enrollment(service, anchor, workset) and not (
            output.get("euid")
            and forecast_scope.library_enrollment(
                service, service._require(output["euid"]), workset
            )
        ):
            raise PermissionError(
                "This physical Plan item needs an enrolled library or a native enrollment in the pilot workset"
            )
    # A picker describes work for a platform. Only physical labware templates
    # may declare their own platform in the reserved template property.
    context_properties = dict(req)
    context_properties["work_platform"] = context_properties.pop("platform")
    context = service._make(
        CONTEXT,
        "Physical picker " + req["activity_key"],
        {**context_properties, "selection_revision": 0},
    )
    if anchor:
        service._edge(context, anchor, "plan_picker_anchor")
    if demand:
        service._edge(context, demand, "plan_picker_pooling_demand")
    service.attach_identifier_reference(
        {
            "source_euid": context.euid,
            "namespace": "ekman",
            "kind": "plan-instance",
            "value": req["plan_id"],
            "canonical_uri": None,
            "relationship_type": "physical_work_for_plan",
            "assertion_authority": "bloom.plan-picker/v1",
            "source_evidence": service.operation_id,
        }
    )
    return {
        "context_euid": context.euid,
        "euid_spec_version": identity(context)["euid_spec_version"],
        "tenant_id": str(context.tenant_id),
        **req,
        "selection_euid": None,
        "selection": {},
    }


def lookup(service, euid):
    obj = service._require(euid)
    if identity(obj)["template_code"] != CONTEXT:
        raise ValueError("Select a physical bench Plan context")
    return obj


def view(service, euid):
    context = lookup(service, euid)
    props = properties(context)
    choices = [
        e.child_instance
        for e in service._lineages_from_parent(context, "recorded_picker_selection")
    ]
    leaves = [
        c
        for c in choices
        if not service._lineages_from_parent(c, "superseded_picker_selection")
    ]
    if len(leaves) > 1:
        raise ValueError("The Plan selection history branches")
    latest = leaves[0] if leaves else None
    worksets = [
        e.parent_instance.euid for e in service._lineages_to_child(context, "member_of")
    ]
    if props.get("pilot_workset_euid") and props["pilot_workset_euid"] not in worksets:
        raise PermissionError(
            "The Plan context lacks its recorded pilot workset membership"
        )
    demands = service._lineages_from_parent(context, "plan_picker_pooling_demand")
    if props.get("pooling_demand_euid") and (
        len(demands) != 1
        or demands[0].child_instance.euid != props["pooling_demand_euid"]
    ):
        raise ValueError("The Plan context lacks its matching physical request")
    return {
        "context_euid": euid,
        "euid_spec_version": identity(context)["euid_spec_version"],
        "tenant_id": str(context.tenant_id),
        **forecast_scope.scope_fields(props.get("pilot_workset_euid")),
        "pooling_demand_euid": props.get("pooling_demand_euid"),
        "platform": props["work_platform"],
        **{
            k: props.get(k)
            for k in (
                "plan_id",
                "activity_key",
                "context_kind",
                "stage",
                "atlas_test_euid",
                "bench_item_euid",
            )
        },
        "selection_euid": latest.euid if latest else None,
        "selection": properties(latest)["result"]["selection"] if latest else {},
        "selection_operation_key": properties(latest)["operation_id"]
        if latest
        else None,
        "selection_revision": props["selection_revision"],
    }


def includes_source(service, candidate, source):
    todo = [candidate]
    seen = set()
    while todo:
        obj = todo.pop()
        if obj.euid == source:
            return True
        if obj.uid not in seen:
            seen.add(obj.uid)
            todo.extend(
                edge.parent_instance
                for edge in service._lineages_to_child(obj, DERIVED)
            )
    return False


def draw_includes_requested_contribution(service, demand_euid, draw):
    from bloom_lims.domain.pooling_queue import LIBRARY, fulfilled, load

    demand, _ = load(service, demand_euid)
    contribution = fulfilled(service, demand)
    if not contribution or contribution["kind"] != "new_contribution":
        return False
    libraries = service._lineages_from_parent(demand, LIBRARY)
    return (
        len(libraries) == 1
        and contribution["pool_euid"] == draw["pool_euid"]
        and contribution["destination_tube_euid"] == draw["source_tube_euid"]
        and contribution["pool_revision"] <= draw["pool_revision"]
        and any(
            member["library_euid"] == libraries[0].child_instance.euid
            for member in draw["members"]
        )
    )


def _has_screening_controls(frozen, ordered_library_euid):
    """Read control roles from the actual libraries on the qualified sheet."""
    has_ordered_library = False
    control_roles = set()
    for member in frozen["members"]:
        roles = {
            source.get("control_role")
            for source in member["specimens"]
            if source.get("control_material_euid")
        }
        if member["library_euid"] == ordered_library_euid:
            has_ordered_library = not roles
        if len(roles) == 1:
            control_roles.update(roles)
    return has_ordered_library and {"positive_control", "ntc"} <= control_roles


def screening_scopes(service, context):
    """Sealed, qualified ONT scopes containing this Plan's library and its controls."""
    from bloom_lims.domain.pooling_queue import LIBRARY, fulfilled, load

    demand, facts = load(service, context["pooling_demand_euid"])
    forecast_scope.require_audience(
        facts, context["work_scope"], context["pilot_workset_euid"]
    )
    if context["work_scope"] != forecast_scope.PILOT or facts["purpose"] != "ont_qc":
        raise ValueError(
            "Select this Test’s ONT screening demand in its nominated workset"
        )
    completed = fulfilled(service, demand)
    if not completed:
        return []
    libraries = service._lineages_from_parent(demand, LIBRARY)
    if completed["kind"] != "new_contribution" or len(libraries) != 1:
        raise ValueError(
            "The screening demand must contribute one known library to the pool"
        )
    pool = service._require(completed["pool_euid"])
    result = []
    for edge in service._lineages_from_parent(
        libraries[0].child_instance, "planned_scope_member"
    ):
        scope = edge.child_instance
        data = properties(scope)
        command = data.get("command", {})
        frozen = data.get("result") or {}
        pools = frozen.get("pools", [])
        qualifications = frozen.get("pool_qualifications", [])
        if (
            data.get("state") == "complete"
            and command.get("method") == "record_pool_scope"
            and command.get("workset_euid") == context["pilot_workset_euid"]
            and not service._lineages_from_parent(scope, "revised_pool_scope")
            and frozen.get("platform") == "ONT"
            and not frozen.get("issues")
            and not frozen.get("excluded_library_euids")
            and frozen.get("sheet_rows")
            and _has_screening_controls(frozen, libraries[0].child_instance.euid)
            and len(pools) == len(qualifications) == 1
            and pools[0]["pool_euid"] == qualifications[0]["pool_euid"] == pool.euid
            and pools[0]["pool_revision"]
            == qualifications[0]["pool_revision"]
            == pool.record_revision
            and qualifications[0].get("decision_receipt_euid")
        ):
            result.append(
                {
                    "scope_receipt_euid": scope.euid,
                    "operation_key": data["operation_id"],
                    "pool_euid": pool.euid,
                    "pool_revision": pool.record_revision,
                    "member_count": len(frozen["members"]),
                    "demux_scope": frozen["demux_scope"],
                    "decision_receipt_euid": qualifications[0]["decision_receipt_euid"],
                    "recorded_at": scope.created_dt.isoformat(),
                }
            )
    return result


def validate(service, context, choice):
    if context["activity_key"] == "ontReferenceScreen":
        if set(choice) != {"ont_qc_scope_operation_key"} or choice[
            "ont_qc_scope_operation_key"
        ] not in {row["operation_key"] for row in screening_scopes(service, context)}:
            raise ValueError(
                "Select a qualified screening sheet containing this Test’s library, a positive control and a no-template control"
            )
    links = []
    platform = context["platform"]
    confirmed = {}
    workset = forecast_scope.selected_workset(
        service, context["work_scope"], context["pilot_workset_euid"]
    )
    if choice.get("pool"):
        selected = choice["pool"]
        forecast_scope.require_audience(
            selected, context["work_scope"], context["pilot_workset_euid"]
        )
        if context.get("pooling_demand_euid") and context[
            "pooling_demand_euid"
        ] not in selected.get("pooling_demand_euids", []):
            raise ValueError(
                "Include the specific Plan pooling request in the selected work"
            )
    if "expected_acquisitions" in choice or choice.get("acquisition_set_closed"):
        if context["stage"] != "draw":
            raise ValueError(
                "A declared acquisition set belongs to a run-draw activity"
            )
        acquisitions = choice.get("expected_acquisitions") or []
        if choice.get("acquisition_set_closed") and not acquisitions:
            raise ValueError(
                "Choose at least one actual run and carrier before closing the expected acquisition set"
            )
        pairs = {(a["run_euid"], a["carrier_euid"]) for a in acquisitions}
        if len(pairs) != len(acquisitions):
            raise ValueError("Choose each expected run and carrier once")
        for run_euid, carrier_euid in sorted(pairs):
            run, carrier = service._require(run_euid), service._require(carrier_euid)
            if (
                run.type != "sequencing-run"
                or carrier.type != "flowcell"
                or any(
                    properties(o).get("platform") != platform for o in (run, carrier)
                )
                or carrier.uid
                not in {
                    e.parent_instance_uid
                    for e in service._lineages_to_child(run, "run_flowcell")
                }
            ):
                raise ValueError(
                    "Select an actual declared run/carrier pair for this platform"
                )
            links.extend(
                ((run, "expected_plan_run"), (carrier, "expected_plan_carrier"))
            )
            if workset:
                forecast_scope.check_acquisition(
                    service,
                    context,
                    [],
                    [carrier],
                    forecast_scope.run_instrument(service, run),
                )
    if choice.get("stock_map_euid"):
        obj, mapping = map_result(service, choice["stock_map_euid"])
        if mapping["platform"] != platform:
            raise ValueError("Index map belongs to a different platform")
        links.append((obj, "selected_index_map"))
    if choice.get("stock_plate"):
        obj, mapping = locate_stock(service, choice["stock_plate"])
        if mapping["platform"] != platform or (
            choice.get("stock_map_euid")
            and choice["stock_map_euid"] != mapping["map_euid"]
        ):
            raise ValueError("Stock plate and selected map do not agree")
        links.append((obj, "selected_index_stock_plate"))
    keys = [
        (field, choice[field], method)
        for field, method in METHODS.items()
        if choice.get(field)
    ]
    keys.extend(
        ("draw_operation_key", key, "record_pool_draw")
        for key in choice.get("draw_operation_keys") or []
    )
    for field, key, method in keys:
        env = service.operation_receipt(key)
        if env["state"] != "complete" or env["command"]["method"] != method:
            raise ValueError(f"{field} must identify a completed {method} operation")
        r = env["result"]
        if method in {"record_pool_draw", "compose_library_pool"}:
            forecast_scope.require_audience(
                env["command"]["request"],
                context["work_scope"],
                context["pilot_workset_euid"],
            )
            demand_euid = context.get("pooling_demand_euid")
            if demand_euid and demand_euid not in r.get("pooling_demand_euids", []):
                # Composition fulfills an initial library request. A later withdrawal
                # preserves its members but can directly fulfill only resequencing.
                if (
                    method != "record_pool_draw"
                    or not draw_includes_requested_contribution(service, demand_euid, r)
                ):
                    raise ValueError(
                        "The selected receipt must fulfill this Plan demand or draw its recorded library contribution"
                    )
        p = r.get("platform") or env["command"]["request"].get("platform")
        if p and p != platform:
            raise ValueError("A selected operation belongs to a different platform")
        if field.startswith("ont_qc") and platform != "ONT":
            raise ValueError("ONT screening evidence needs an ONT context")
        if field == "stock_copy_operation_key":
            if any(i["platform"] != platform for i in r["plates"]):
                raise ValueError("The stock copies belong to another platform")
            if (
                choice.get("stock_map_euid")
                and r["map_euid"] != choice["stock_map_euid"]
            ):
                raise ValueError("Stock copies use a different map")
        if (
            field == "stock_map_operation_key"
            and choice.get("stock_map_euid")
            and r["map_euid"] != choice["stock_map_euid"]
        ):
            raise ValueError("Stock map EUID and operation differ")
        if field == "stock_assignment_operation_key":
            _, mapping = locate_stock(service, {"euid": r["plate_euid"]})
            if mapping["platform"] != platform:
                raise ValueError("Applied stock and Plan platforms differ")
            if (
                choice.get("stock_plate")
                and locate_stock(service, choice["stock_plate"])[0].euid
                != r["plate_euid"]
            ):
                raise ValueError("The recorded assignment used another stock plate")
        if field == "pool_commit_operation_key":
            selected_proposal = choice.get("proposal_euid")
            if (selected_proposal and selected_proposal != r["proposal_euid"]) or (
                not selected_proposal and context["context_kind"] != "test"
            ):
                raise ValueError("Pool completion must cite the selected proposal")
        if field == "draw_operation_key":
            draw_pool = service._require(r["pool_euid"])
            if properties(draw_pool).get("platform") != platform:
                raise ValueError("The draw belongs to a different platform")
        confirmed.setdefault(field, []).append(r)
        links.append((service._require(r["operation_receipt_euid"]), field))
    if choice.get("proposal_euid"):
        p, r = record(service, choice["proposal_euid"], "prepare_pool_proposal")
        if r["decision_input"]["platform"] != platform or (
            not choice.get("pool") and not confirmed.get("pool_commit_operation_key")
        ):
            raise ValueError("The proposal needs its exact selected physical pool")
        for k, v in r["selection"].items() if choice.get("pool") else []:
            supplied = choice["pool"].get(k)
            if (
                sorted(supplied or []) != sorted(v)
                if k == "source_well_euids"
                else supplied != v
            ):
                raise ValueError("The proposal differs from the staff selection")
        links.append((p, "selected_pool_proposal"))
    recorded_selection = bool(
        choice.get("proposal_euid") and confirmed.get("pool_commit_operation_key")
    )
    if choice.get("pool"):
        spec = choice["pool"]
        if workset and not recorded_selection:
            from bloom_lims.domain.library_pool import selection

            # Composition changes occupancy and revision. An already recorded
            # composition identifies its original selection through its frozen proposal.
            selection(service, spec)
        if spec["platform"] != platform:
            raise ValueError("The physical pool platform differs from the Plan")
        wells = [service._holder(euid) for euid in spec["source_well_euids"]]
        if any(w.type != "well" for w in wells):
            raise ValueError("Choose actual physical library wells")
        links.extend((w, "selected_library_well") for w in wells)
        links.append(
            (
                service._holder(spec["destination_tube_euid"]),
                "selected_pool_destination",
            )
        )
    if context["context_kind"] == "test" and context["stage"] in {
        "pool",
        "draw",
        "index",
    }:
        anchor = service._require(context["bench_item_euid"])
        completed = service._lineages_from_parent(anchor, "bench_finished_by_command")
        source = properties(anchor)["biospecimen_euid"]
        library = None
        if properties(anchor)["stage"] == "library_prep" and len(completed) == 1:
            output = properties(completed[0].child_instance).get("result", {})
            library = (output.get("material") or {}).get("euid")
        groups = []
        if choice.get("pool") and not recorded_selection:
            groups.append(
                [
                    service._content(service._holder(i))
                    for i in choice["pool"]["source_well_euids"]
                ]
            )
        for data in confirmed.get("draw_operation_key", []):
            groups.append(
                [service._require(m["library_euid"]) for m in data["members"]]
            )
        for data in confirmed.get("pool_commit_operation_key", []):
            groups.append(
                [service._require(euid) for euid in data["contributed_library_euids"]]
            )
        for data in confirmed.get("stock_assignment_operation_key", []):
            groups.append(
                [service._require(m["library_euid"]) for m in data["assignments"]]
            )
        if library and any(
            library not in {obj.euid for obj in group} for group in groups
        ):
            raise ValueError(
                "The selected receipt must include the exact library produced by this Plan"
            )
        if not library and any(
            not any(includes_source(service, obj, source) for obj in group)
            for group in groups
        ):
            raise ValueError(
                "The selected work does not include the BioSpecimen of this Plan item"
            )
    return links


def select_items(service, req):
    context = lookup(service, req["context_euid"])
    lock_records(service.session, [context])
    current = view(service, context.euid)
    if req["expected_selection_euid"] != current["selection_euid"]:
        raise RevisionConflict("Another operator changed this Plan selection")
    old = current["selection"]
    new = deepcopy(old)
    patch = req["selection"]
    if not patch:
        raise ValueError("Submit a physical selection or owning operation")
    if (
        old.get("acquisition_set_closed")
        and "expected_acquisitions" in patch
        and patch["expected_acquisitions"] != old.get("expected_acquisitions")
        and patch.get("acquisition_set_closed") is not False
    ):
        raise ValueError(
            "Explicitly reopen the accepted acquisition set when revising its runs or carriers"
        )
    if "pool" in patch and patch["pool"] != old.get("pool"):
        for key in (
            "proposal_euid",
            "pool_commit_operation_key",
            "draw_operation_key",
            "draw_operation_keys",
        ):
            new.pop(key, None)
    new.update(patch)
    for obj, relation in validate(service, current, new):
        service._link_once(service.receipt, obj, relation)
    service._edge(context, service.receipt, "recorded_picker_selection")
    if current["selection_euid"]:
        service._edge(
            service._require(current["selection_euid"]),
            service.receipt,
            "superseded_picker_selection",
        )
    state = deepcopy(context.json_addl)
    state["properties"]["selection_revision"] += 1
    apply_guarded_fields(
        service.session,
        context,
        {"json_addl": state},
        expected_revision=context.record_revision,
    )
    return {
        **current,
        "selection_euid": service.receipt.euid,
        "selection_operation_key": service.operation_id,
        "selection": new,
        "selection_revision": state["properties"]["selection_revision"],
        "selected_at": service.receipt.created_dt.isoformat(),
        "operator": service.email,
    }
