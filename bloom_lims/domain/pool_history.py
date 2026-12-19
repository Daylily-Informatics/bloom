"""Material pulled at a particular time is independent of later additions to its source."""

from daylily_tapdb.audit import query_audit_trail
from daylily_tapdb.euid import binding_spec_version
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.revisions import RevisionConflict, lock_records
from sqlalchemy import select

from bloom_lims.domain.labware import DERIVED, HOLD, labware_edge, properties
from bloom_lims.domain.library_pool import is_sequencing_pool
from bloom_lims.schemas.index_stock import LAB_POOL_RULE_SCOPE


def qualified_membership(service, pool):
    matches = []
    for edge in service._lineages_to_child(pool, "contributes_to_pool"):
        r = edge.parent_instance
        p = properties(r)
        result = p.get("result", {})
        if (
            p.get("state") == "complete"
            and result.get("pool_euid") == pool.euid
            and result.get("pool_revision") == pool.record_revision
            and result.get("decision_receipt_euid")
        ):
            matches.append((r, result))
    return (
        max(matches, key=lambda pair: (pair[0].created_dt, pair[0].uid))
        if matches
        else None
    )


def qualification(service, pool):
    accepted = qualified_membership(service, pool)
    if not accepted:
        raise ValueError(
            f"Pool {pool.euid} revision {pool.record_revision} needs a versioned eligibility decision"
        )
    membership, _ = accepted
    scopes = [
        properties(edge.parent_instance).get("result", {}).get("policy_scope")
        for edge in service._lineages_to_child(membership, "authorized_pool_commit")
    ]
    if scopes != [LAB_POOL_RULE_SCOPE]:
        raise PermissionError(
            "The selected pool revision needs an eligibility decision approved for ordinary laboratory work"
        )
    return accepted


def record_draw(service, request):
    pool = service._require(request["pool_euid"])
    tube = service._holder(request["source_tube_euid"])
    run = service._require(request["run_euid"])
    carrier = service._require(request["carrier_euid"])
    lock_records(service.session, [pool, tube, run, carrier])
    platform = properties(pool).get("platform")
    if (
        not is_sequencing_pool(pool)
        or tube.type != "tube"
        or service._content(tube).uid != pool.uid
        or run.type != "sequencing-run"
        or carrier.type != "flowcell"
        or any(properties(obj).get("platform") != platform for obj in (run, carrier))
    ):
        raise ValueError(
            "Draw requires the actual source tube and pool, a run and a platform-matched carrier"
        )
    if pool.record_revision != request["expected_pool_revision"]:
        raise RevisionConflict("Pool membership changed before this draw")
    witness, accepted = qualification(service, pool)
    from bloom_lims.domain.forecast_scope import (
        check_acquisition,
        check_selection,
        run_instrument,
    )

    workset = check_acquisition(
        service, request, [pool], [carrier], run_instrument(service, run)
    )
    if workset:
        check_selection(service, request, tube, pool, accepted["members"])
        if not any(
            e.parent_instance_uid == carrier.uid
            for e in service._lineages_to_child(run, "run_flowcell")
        ):
            raise ValueError(
                "The pilot withdrawal must name a carrier registered for this run"
            )
    service._edge(service.receipt, pool, "withdrawn_pool")
    service._edge(service.receipt, tube, "withdrawn_from_tube")
    service._edge(service.receipt, run, "withdrawal_for_run")
    service._edge(service.receipt, carrier, "withdrawal_for_carrier")
    service._edge(service.receipt, witness, "draw_uses_pool_qualification")
    if request.get("withdrawal_evidence"):
        service._dewey_evidence(
            service.receipt, request["withdrawal_evidence"], "withdrawal_source"
        )
    members = accepted["members"]
    from bloom_lims.domain.pooling_queue import fulfill_draw

    fulfill_draw(service, request, members)
    for m in members:
        service._edge(
            service.receipt,
            service._require(m["library_euid"]),
            "withdrawn_library_member",
        )
    return {
        "basis": "recorded_draw",
        **(
            {k: request[k] for k in ("work_scope", "pilot_workset_euid")}
            if workset
            else {}
        ),
        "pool_euid": pool.euid,
        "pool_revision": pool.record_revision,
        "source_tube_euid": tube.euid,
        "run_euid": run.euid,
        "carrier_euid": carrier.euid,
        "drawn_at": service.receipt.created_dt.isoformat(),
        "operator": service.email,
        "members": members,
        "pooling_demand_euids": request.get("pooling_demand_euids", []),
        "proposal_euid": accepted["proposal_euid"],
        "decision_receipt_euid": accepted["decision_receipt_euid"],
        "rule_pin": accepted["rule_pin"],
    }


def draws(service, pool, run_euid=None, carrier_euid=None):
    values = []
    for edge in service._lineages_to_child(pool, "withdrawn_pool"):
        rec = edge.parent_instance
        p = properties(rec)
        result = p.get("result") or {}
        if (
            p.get("state") == "complete"
            and p.get("command", {}).get("method") == "record_pool_draw"
            and result.get("pool_euid") == pool.euid
            and (run_euid is None or result["run_euid"] == run_euid)
            and (carrier_euid is None or result["carrier_euid"] == carrier_euid)
        ):
            values.append(result)
    return sorted(values, key=lambda i: (i["drawn_at"], i["operation_receipt_euid"]))


def pools_for_library(service, library, run_euid=None):
    if (library.category, library.type) != ("material", "library"):
        raise ValueError("Select a physical library")
    results = {}
    for edge in service._lineages_from_parent(library, DERIVED):
        pool = edge.child_instance
        if not is_sequencing_pool(pool) or pool.euid in results:
            continue
        owners = service._lineages_to_child(pool, HOLD)
        actions = []
        for claim in service._lineages_to_child(pool, "contributes_to_pool"):
            r = properties(claim.parent_instance).get("result") or {}
            included = r.get(
                "contributed_library_euids", r.get("source_material_euids", [])
            )
            if library.euid in included:
                actions.append(
                    {
                        k: r.get(k)
                        for k in (
                            "operation_id",
                            "operation_receipt_euid",
                            "proposal_euid",
                            "decision_receipt_euid",
                            "pool_revision",
                        )
                    }
                )
        ds = [
            d
            for d in draws(service, pool, run_euid)
            if any(m["library_euid"] == library.euid for m in d["members"])
        ]
        results[pool.euid] = {
            "pool_euid": pool.euid,
            "pool_revision": pool.record_revision,
            "platform": properties(pool)["platform"],
            "destination_tube_euid": owners[0].parent_instance.euid
            if len(owners) == 1
            else None,
            "membership_edge_euid": edge.euid,
            "contributed_at": edge.created_dt.isoformat(),
            "contribution_receipts": actions,
            "draws": ds,
        }
    return {"library_euid": library.euid, "pools": list(results.values())}


def _edge_at(service, edge, at):
    if edge.created_dt > at:
        return False
    # Unchanged native edges retain their original state. Inspect the owner
    # audit where an edge was retired, restored or its relationship was revised.
    if edge.record_revision == 1 or (
        edge.modified_dt is not None and edge.modified_dt <= at
    ):
        return not edge.is_deleted and edge.relationship_type == DERIVED
    scope = dict(
        euid=edge.euid,
        record_table="generic_instance_lineage",
        domain_code=service.domain_code,
        issuer_app_code=service.owner_repo_name,
        limit=1,
    )
    prior = query_audit_trail(service.session, until=at, order="desc", **scope)
    state = prior[0].after_state if prior else None
    if state is None:
        following = query_audit_trail(service.session, since=at, order="asc", **scope)
        state = following[0].before_state if following else None
    if state is None:
        return None
    if not state.get("is_deleted", False) and state.get("relationship_type") == DERIVED:
        if (
            state.get("parent_instance_uid", edge.parent_instance_uid),
            state.get("child_instance_uid", edge.child_instance_uid),
        ) != (edge.parent_instance_uid, edge.child_instance_uid):
            return None
        return True
    return False


def parent_edges_at(service, obj, at):
    if at is None:
        return service._lineages_to_child(obj, DERIVED), []
    model = generic_instance_lineage
    candidates = service.session.scalars(
        select(model)
        .where(
            *service._scope(model),
            model.child_instance_uid == obj.uid,
            model.created_dt <= at,
        )
        .order_by(model.created_dt, model.uid)
    ).all()
    active, unknown = [], []
    for edge in candidates:
        if edge.relationship_type != DERIVED and edge.record_revision == 1:
            continue
        valid = _edge_at(service, edge, at)
        if valid is None:
            unknown.append(edge.euid)
        elif valid:
            active.append(edge)
    return active, unknown


def ancestry_at(service, pool, at):
    """Follow each parent edge at the time that input was consumed, including nested pools."""
    rows, unresolved = {}, []

    def visit(obj, as_of, path, stack):
        if obj.uid in stack:
            unresolved.append({"euid": obj.euid, "reason": "material cycle"})
            return
        if not is_sequencing_pool(obj):
            if obj.type == "library":
                rows.setdefault(obj.euid, []).append(path)
            else:
                unresolved.append(
                    {"euid": obj.euid, "reason": "library identity unresolved"}
                )
            return
        edges, unknown = parent_edges_at(service, obj, as_of)
        unresolved.extend(
            {"euid": e, "reason": "membership audit does not establish prior state"}
            for e in unknown
        )
        for e in edges:
            visit(
                e.parent_instance,
                e.created_dt,
                [*path, {"euid": e.euid, "recorded_at": e.created_dt.isoformat()}],
                stack | {obj.uid},
            )
        if not edges:
            unresolved.append(
                {
                    "euid": obj.euid,
                    "reason": "no proved incoming membership at the supplied draw time",
                }
            )

    visit(pool, at, [], set())
    return {
        "members": [
            {"library_euid": k, "contribution_paths": v}
            for k, v in sorted(rows.items())
        ],
        "unresolved": unresolved,
        "as_of": at.isoformat(),
        "basis": "dated_native_lineage",
    }


def recorded_carrier_transfers(service, pool, carrier):
    """An ordinary material transfer into a carrier can document its physical load."""
    loads = []
    for edge in service._lineages_from_parent(pool, DERIVED, include_deleted=True):
        receipt_euid = labware_edge(edge).get("operation_receipt_euid")
        if not receipt_euid:
            continue
        receipt = service._require(receipt_euid)
        props = properties(receipt)
        recorded = props.get("result") or {}
        if (
            props.get("state") != "complete"
            or props.get("command", {}).get("method") != "transfer"
            or (recorded.get("holder") or {}).get("euid") != carrier.euid
            or (recorded.get("material") or {}).get("euid") != edge.child_instance.euid
            or pool.euid not in recorded.get("source_material_euids", [])
        ):
            continue
        snapshot = ancestry_at(service, pool, edge.created_dt)
        loads.append(
            {
                **snapshot,
                "basis": "native_material_transfer_to_carrier",
                "carrier_euid": carrier.euid,
                "pool_euid": pool.euid,
                "transfer_euid": receipt.euid,
                "transfer_key": props["operation_id"],
                "contribution_edge_euid": edge.euid,
                "drawer_recorded_run_euid": None,
            }
        )
    return loads


def historic_members(service, pool, run, carrier_euid=None):
    native_draws = draws(service, pool, run.euid, carrier_euid)
    if native_draws:
        return {"status": "recorded_draw", "draws": native_draws}
    evidence = []
    for edge in service._lineages_from_parent(run, "observed_dataset_source"):
        receipt = edge.child_instance
        r = properties(receipt).get("result") or {}
        command = properties(receipt).get("command", {}).get("request", {})
        if (
            r.get("mode") != "observed"
            or r.get("observed_run_euid") != run.euid
            or (
                carrier_euid is not None
                and command.get("observed_carrier_euid") != carrier_euid
            )
        ):
            continue
        intent = service._require(r["intent_receipt_euid"])
        saved = properties(intent).get("result") or {}
        entry = next(
            (p for p in saved.get("pools", []) if p["pool_euid"] == pool.euid), None
        )
        if entry:
            exact = [
                m
                for m in saved.get("members", [])
                if any(c["pool_euid"] == pool.euid for c in m["contributions"])
            ]
            evidence.append(
                {
                    "receipt_euid": intent.euid,
                    "reconciliation_euid": receipt.euid,
                    "pool": entry,
                    "members": exact,
                }
            )
    carrier_loads = []
    if carrier_euid:
        carrier = service._require(carrier_euid)
        if carrier.type != "flowcell":
            raise ValueError("Choose a physical sequencing carrier")
        associated = any(
            e.parent_instance_uid == carrier.uid
            for e in service._lineages_to_child(run, "run_flowcell")
        )
        if associated:
            carrier_loads = recorded_carrier_transfers(service, pool, carrier)
    if evidence:
        return {
            "status": "reconciled_frozen_scope",
            "records": evidence,
            "native_carrier_transfers": carrier_loads,
        }
    if carrier_loads:
        return {
            "status": "carrier_load_recorded",
            "native_carrier_transfers": carrier_loads,
            "run_attribution": "The carrier transfer records no specific run; each timestamp identifies its physical load.",
        }
    # A planned run registration or when a file was first observed is not a physical draw timestamp.
    return {
        "status": "draw_time_unresolved",
        "reason": "No recorded draw or reconciled frozen membership for this run.",
    }


def _observed_registration(service, run):
    for edge in service._lineages_to_child(run, "operation_output"):
        receipt = edge.parent_instance
        data = properties(receipt)
        command = data.get("command", {})
        if (
            data.get("state") != "complete"
            or command.get("method") != "register_observed_run"
        ):
            continue
        request = command["request"]
        state = data["result"].get("owy_state")
        return {
            "run_euid": run.euid,
            "observed_run_euid": run.euid,
            "platform": request["platform"],
            "registration_receipt_euid": receipt.euid,
            "registration_key": data["operation_id"],
            "dataset_revision": request["dataset_revision"],
            "dataset_uri": request["storage_uri"],
            "owy_state": state,
            "owy_state_uri": state["uri"] if state else None,
            "owy_state_status": "registered" if state else "awaiting_owy_state",
        }
    return None


def _member_reconciliation(service, receipt):
    """Resolve both runs from their typed receipt edges. Strings alone cannot link runs."""
    data = properties(receipt)
    command, result = data.get("command", {}), data.get("result") or {}
    if (
        data.get("state") != "complete"
        or command.get("method") != "reconcile_pool_scope"
    ):
        return None
    request = command["request"]
    mode = result.get("mode")
    if mode not in {"observed", "historical_replay"}:
        return None
    observed_relation = (
        "observed_dataset_source" if mode == "observed" else "historical_dataset_source"
    )
    planned_relation = (
        "planned_run_reconciled" if mode == "observed" else "pilot_replay_run"
    )
    sources = service._lineages_to_child(receipt, observed_relation)
    if len(sources) != 1 or sources[0].parent_instance.euid != result.get(
        "observed_run_euid"
    ):
        return None
    plans = service._lineages_to_child(receipt, planned_relation)
    plan_euid = plans[0].parent_instance.euid if len(plans) == 1 else None
    if len(plans) > 1 or request.get("planned_run_euid") != plan_euid:
        return None
    scope = service._require(result["intent_receipt_euid"])
    superseded = bool(
        service._lineages_from_parent(receipt, "revised_pool_reconciliation")
        or service._lineages_from_parent(scope, "revised_pool_scope")
    )
    replay = None
    if mode == "historical_replay" and request.get(
        "source_reconciliation_receipt_euid"
    ):
        origins = service._lineages_to_child(
            receipt, "historical_reconciliation_source"
        )
        carriers = service._lineages_to_child(receipt, "pilot_replay_carrier")
        worksets = service._lineages_to_child(receipt, "pilot_replay_workset")
        if len(origins) != 1 or len(carriers) != 1 or len(worksets) != 1:
            return None
        origin = origins[0].parent_instance
        if properties(origin).get("result", {}).get("mode") != "observed":
            return None
        original = _member_reconciliation(service, origin)
        if not original:
            return None
        superseded |= not original["current"]
        replay = {
            "mode": mode,
            "source_reconciliation_receipt_euid": origin.euid,
            "source_reconciliation_key": original["data"]["operation_id"],
            "planned_carrier_euid": carriers[0].parent_instance.euid,
            "observed_carrier_euid": original["carrier_euid"],
            "workset_euid": worksets[0].parent_instance.euid,
            "replay_mapping": request["replay_mapping"],
            "physical_continuity_claimed": False,
        }
    return {
        "receipt": receipt,
        "data": data,
        "request": request,
        "result": result,
        "scope": scope,
        "observed_run_euid": sources[0].parent_instance.euid,
        "planned_run_euid": plan_euid,
        "carrier_euid": replay["planned_carrier_euid"]
        if replay
        else request["observed_carrier_euid"],
        "mode": mode,
        "replay": replay,
        "current": not superseded,
    }


def run_evidence(service, library, run_euid=None, carrier_euid=None):
    if (library.category, library.type) != ("material", "library"):
        raise ValueError("Select a native physical library")
    if carrier_euid and service._require(carrier_euid).type != "flowcell":
        raise ValueError("Select a physical sequencing carrier")

    resolved = {}

    def registration(euid):
        if euid not in resolved:
            resolved[euid] = _observed_registration(service, service._require(euid))
        return resolved[euid]

    candidates = None
    selected = None
    if run_euid:
        run = service._require(run_euid)
        if run.type != "sequencing-run":
            raise ValueError("Select a registered sequencing run")
        native = registration(run_euid)
        relation = "observed_dataset_source" if native else "planned_run_reconciled"
        bindings = []
        for edge in service._lineages_from_parent(run, relation):
            binding = _member_reconciliation(service, edge.child_instance)
            if (
                binding
                and binding["mode"] == "observed"
                and binding["current"]
                and (not carrier_euid or binding["carrier_euid"] == carrier_euid)
            ):
                bindings.append(binding)
        actual_ids = sorted({b["observed_run_euid"] for b in bindings})
        plan_ids = sorted(
            {b["planned_run_euid"] for b in bindings if b["planned_run_euid"]}
        )
        candidates = {run_euid} if native else set(actual_ids)
        selected = {
            "requested_run_euid": run_euid,
            "run_euid": None,
            "observed_run_euid": None,
            "planned_run_euid": run_euid
            if not native
            else (plan_ids[0] if len(plan_ids) == 1 else None),
            "planned_run_euids": plan_ids if native else [run_euid],
            "candidate_observed_run_euids": [run_euid] if native else actual_ids,
            "binding_receipts": [
                {
                    "receipt_euid": b["receipt"].euid,
                    "operation_key": b["data"]["operation_id"],
                    "planned_run_euid": b["planned_run_euid"],
                    "observed_run_euid": b["observed_run_euid"],
                    "carrier_euid": b["carrier_euid"],
                }
                for b in bindings
            ],
            "carrier_euid": carrier_euid,
            "owy_state_uri": None,
            "owy_state": None,
            "owy_state_status": "awaiting_owy_observation",
            "status": "awaiting_run_binding",
        }
        if native:
            selected.update(
                native,
                status="resolved",
                carrier_binding="bound" if bindings else "unconfirmed",
                planned_binding=(
                    "unbound"
                    if not plan_ids
                    else "resolved"
                    if len(plan_ids) == 1
                    else "multiple_plans"
                ),
            )
        elif len(actual_ids) == 1:
            native = registration(actual_ids[0])
            if native:
                selected.update(native, status="resolved", carrier_binding="bound")
        elif len(actual_ids) > 1:
            selected.update(
                status="ambiguous_observed_run",
                owy_state_status="ambiguous_observed_run",
            )

    observations, historical, superseded, ambiguous = [], [], [], []
    for edge in service._lineages_from_parent(library, "planned_scope_member"):
        scope = edge.child_instance
        for link in service._lineages_from_parent(scope, "reconciles_pool_scope"):
            binding = _member_reconciliation(service, link.child_instance)
            if not binding or (
                carrier_euid and binding["carrier_euid"] != carrier_euid
            ):
                continue
            actual = binding["observed_run_euid"]
            if run_euid and run_euid not in {actual, binding["planned_run_euid"]}:
                continue
            request = binding["request"]
            member = next(
                (
                    m
                    for m in binding["result"]["members"]
                    if m["library_euid"] == library.euid
                ),
                None,
            )
            if not member:
                continue
            source = registration(actual) or {}
            datasets = [
                m["dataset"]
                for m in request["rows"]
                if m["row_key"] in member.get("row_keys", ())
            ]
            record = {
                "scope_key": properties(scope)["operation_id"],
                "scope_receipt_euid": scope.euid,
                "observed_key": binding["data"]["operation_id"],
                "observed_receipt_euid": link.child_instance.euid,
                "library_euid": library.euid,
                "run_euid": actual,
                "observed_run_euid": actual,
                "planned_run_euid": binding["planned_run_euid"],
                "carrier_euid": binding["carrier_euid"],
                "mode": binding["mode"],
                "current": binding["current"],
                "member_status": member["status"],
                "member": member,
                "dataset": datasets[0] if len(datasets) == 1 else None,
                "owy_state_uri": source.get("owy_state_uri"),
                "owy_state_status": source.get(
                    "owy_state_status", "awaiting_owy_observation"
                ),
            }
            if binding["replay"]:
                record.update(binding["replay"])
            if not binding["current"]:
                superseded.append(record)
            elif binding["mode"] == "historical_replay":
                historical.append(record)
            elif selected and selected["status"] == "ambiguous_observed_run":
                ambiguous.append(record)
            elif candidates is None or actual in candidates:
                observations.append(record)

    if selected and not observations:
        # A mapped library can use the old registration, but the planned carrier
        # and the replay receipt must never become physical acquisition evidence.
        mapped = [
            row
            for row in historical
            if row.get("source_reconciliation_receipt_euid")
            and row["member_status"] == "replay_mapped"
        ]
        if mapped:
            selected = _mapped_registration(
                run_euid, carrier_euid, mapped, registration
            )
    return {
        "library_euid": library.euid,
        "library_euid_spec_version": binding_spec_version(library.euid_spec_version),
        "registration": selected,
        "observations": observations,
        "superseded_observations": superseded,
        "ambiguous_observations": ambiguous,
        "historical_references": historical,
    }


def _mapped_registration(run_euid, carrier_euid, mapped, registration):
    actual_ids = sorted({row["observed_run_euid"] for row in mapped})
    plans = sorted({row["planned_run_euid"] for row in mapped})
    selected = {
        "requested_run_euid": run_euid,
        "carrier_euid": carrier_euid,
        "planned_run_euid": plans[0] if len(plans) == 1 else None,
        "planned_run_euids": plans,
        "candidate_observed_run_euids": actual_ids,
        "run_euid": None,
        "observed_run_euid": None,
        "owy_state": None,
        "owy_state_uri": None,
        "owy_state_status": "awaiting_owy_observation",
        "status": "awaiting_run_binding",
        "binding_receipts": [
            {
                "receipt_euid": row["observed_receipt_euid"],
                "operation_key": row["observed_key"],
                "mode": row["mode"],
                "planned_run_euid": row["planned_run_euid"],
                "observed_run_euid": row["observed_run_euid"],
                "carrier_euid": row["carrier_euid"],
                "planned_carrier_euid": row["planned_carrier_euid"],
                "observed_carrier_euid": row["observed_carrier_euid"],
                "source_reconciliation_receipt_euid": row[
                    "source_reconciliation_receipt_euid"
                ],
                "physical_continuity_claimed": False,
            }
            for row in mapped
        ],
    }
    if len(mapped) != 1:
        selected.update(
            status="ambiguous_observed_run",
            owy_state_status="ambiguous_observed_run",
        )
        return selected
    row = mapped[0]
    source = registration(row["observed_run_euid"])
    if source:
        selected.update(
            source,
            status="resolved",
            mode="historical_replay",
            member_status="replay_mapped",
            carrier_binding="replay_mapped",
            carrier_euid=row["carrier_euid"],
            planned_carrier_euid=row["planned_carrier_euid"],
            observed_carrier_euid=row["observed_carrier_euid"],
            workset_euid=row["workset_euid"],
            source_reconciliation_receipt_euid=row[
                "source_reconciliation_receipt_euid"
            ],
            source_reconciliation_key=row["source_reconciliation_key"],
            source_library_euid=row["member"]["source_library_euid"],
            replay_mapping=row["replay_mapping"],
            physical_continuity_claimed=False,
        )
    return selected
