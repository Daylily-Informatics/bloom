"""Bind an authorized decision to the exact proposed physical pool snapshot."""

import hashlib
import json
import os
from pathlib import Path

from daylily_tapdb.euid import binding_spec_version
from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records
from pydantic import ValidationError
from sqlalchemy import exists, select
from sqlalchemy.orm import aliased

from bloom_lims.domain.labware import RECEIPT_TEMPLATE, properties
from bloom_lims.domain.library_pool import is_sequencing_pool, selection
from bloom_lims.schemas.index_stock import LAB_POOL_RULE_SCOPE, RulePin
from bloom_lims.schemas.labware import DeweyEvidence

REGISTRY_SCOPES = {"pilot-research", LAB_POOL_RULE_SCOPE}
SELECTION = (
    "platform",
    "name",
    "destination_tube_euid",
    "source_well_euids",
    "prior_pool_euid",
    "expected_pool_revision",
)


def governs(service, items=(), request=None):
    """Apply the physical pool contract to sequencing pools and registered index work."""
    if request and (
        request.get("proposal_euid") or request.get("decision_receipt_euid")
    ):
        return True
    for item in items:
        if is_sequencing_pool(item):
            return True
        if item.type == "library" and (
            service._lineages_from_parent(item, "library_uses_registered_index_map")
            or service._lineages_to_child(item, "requested_pool_library")
        ):
            return True
    return False


def decode_entry(entry):
    pin = RulePin.model_validate(entry["rule_pin"]).model_dump(mode="json")
    proof = entry.get("approval_evidence")
    if proof is not None:
        proof = DeweyEvidence.model_validate(proof).model_dump(mode="json")
        if proof["object_kind"] != "file":
            raise ValueError(
                "A policy approval must identify a specific Dewey file revision"
            )
    return {"rule_pin": pin, "approval_evidence": proof}


def policy_registry():
    raw = os.environ.get("BLOOM_POOL_RULE_POLICIES_JSON")
    if not raw:
        return {
            "default_scope": None,
            "policies": {},
            "retained": {},
            "status": "awaiting_approval",
        }
    try:
        config = json.loads(raw)
        current = config["policies"]
        retained = config.get("retained", {})
        if (
            not isinstance(current, dict)
            or not isinstance(retained, dict)
            or not set(current) <= REGISTRY_SCOPES
            or not set(retained) <= REGISTRY_SCOPES
        ):
            raise ValueError("Unexpected pool policy scope")
        default = config.get("default_scope")
        if default is not None and default not in current:
            raise ValueError("The default policy scope is not configured")

        policies = {k: decode_entry(v) for k, v in current.items()}
        previous = {k: [decode_entry(i) for i in v] for k, v in retained.items()}
        active = policies.get(LAB_POOL_RULE_SCOPE)
        return {
            "default_scope": LAB_POOL_RULE_SCOPE if active else None,
            "policies": policies,
            "retained": previous,
            "status": "configured"
            if active and active["approval_evidence"]
            else "awaiting_approval",
        }
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        raise ValueError("The configured Bloom pool rule registry is invalid") from exc


def entry_for(
    scope, pin=None, *, tenant_id=None, proposal_digest=None, recorded_evidence=None
):
    registry = policy_registry()
    if scope != LAB_POOL_RULE_SCOPE:
        raise ValueError("New pool decisions require the lab-approved rule scope")
    approval_path = os.environ.get("BLOOM_POOL_PROPOSAL_APPROVALS_FILE")
    if proposal_digest and tenant_id and approval_path:
        path = Path(approval_path)
        if not path.is_absolute():
            raise ValueError("Configure an absolute pool proposal approval path")
        grants = json.loads(path.read_text())
        approved = grants.get(str(tenant_id), {}).get(proposal_digest)
        if approved is not None:
            entry = decode_entry(approved)
            if pin != entry["rule_pin"] or not entry["approval_evidence"]:
                raise ValueError(
                    "The pool approval requires its exact rule pin and Dewey revision"
                )
            if (
                recorded_evidence is None
                or entry["approval_evidence"] == recorded_evidence
            ):
                return scope, {**entry, "proposal_digest": proposal_digest}
    current = registry["policies"].get(scope)
    if not current:
        raise ValueError("The lab-approved pool policy needs its registered rule pin")
    if pin is None:
        return scope, current
    matches = [
        i
        for i in [current, *registry["retained"].get(scope, [])]
        if i["rule_pin"] == pin
    ]
    if len(matches) != 1:
        raise ValueError("The exact policy pin is missing or ambiguous in its scope")
    return scope, matches[0]


def proposal_approval(proposal, tenant_id):
    """Keep the draft's recorded grant while authorized. Never substitute a different grant."""
    recorded = proposal.get("approval_evidence")
    _, entry = entry_for(
        proposal["policy_scope"],
        proposal["rule_pin"],
        tenant_id=tenant_id,
        proposal_digest=proposal["proposal_digest"],
        recorded_evidence=recorded,
    )
    proof = entry["approval_evidence"]
    if not proof or (recorded is not None and proof != recorded):
        return None
    return entry


def record(service, euid, method):
    obj = service._require(euid)
    props = properties(obj)
    methods = (method,) if isinstance(method, str) else method
    if (
        (obj.category, obj.type, obj.subtype) != ("data", "operation", "lab-action")
        or props.get("state") != "complete"
        or props.get("command", {}).get("method") not in methods
    ):
        raise ValueError(
            "The selected native operation must be a completed " + ", ".join(methods)
        )
    return obj, props["result"]


def digest(value):
    payload = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def physical_selection(request):
    fields = {key: request.get(key) for key in SELECTION}
    if request.get("proposed_amounts"):
        fields["proposed_amounts"] = request["proposed_amounts"]
    if request.get("pilot_workset_euid"):
        fields.update(
            work_scope=request["work_scope"],
            pilot_workset_euid=request["pilot_workset_euid"],
        )
    return fields


def snapshot(request, facts, holders, scope, pin):
    if scope != LAB_POOL_RULE_SCOPE or request.get("pilot_workset_euid"):
        raise PermissionError(
            "This physical selection requires an ordinary lab-approved pool proposal"
        )
    data = {
        "contract": "bloom.whole-pool-input/v1",
        "platform": request["platform"],
        "pool_kind": "sequencing",
        "demux_scope": "physical_pool",
        "members": facts["members"],
        "structural_issues": list(facts["issues"]),
        "pool_euid": facts["pool_euid"],
        "pool_revision": facts["pool_revision"],
        "destination_tube_euid": facts["destination_tube_euid"],
        "source_well_euids": sorted(request["source_well_euids"]),
        "source_well_revisions": {h.euid: h.record_revision for h in holders},
    }
    return data, digest(
        {
            "selection": {
                **physical_selection(request),
                "source_well_euids": sorted(request["source_well_euids"]),
            },
            "decision_input": data,
            "rule_pin": pin,
            "policy_scope": scope,
        }
    )


def prepare(service, request):
    scope, entry = entry_for(
        request.get("policy_scope"),
        request.get("rule_pin"),
        tenant_id=service.tenant_id,
        proposal_digest=request["requested_digest"],
    )
    facts, dest, prior, holders, portions = selection(service, request)
    data, version = snapshot(request, facts, holders, scope, entry["rule_pin"])
    if request["requested_digest"] != version:
        raise RevisionConflict(
            "The source changed before the proposal was recorded. Prepare it from the current selections."
        )
    for holder in holders:
        service._link_once(service.receipt, holder, "proposed_source_library_well")
    for portion in portions:
        service._link_once(service.receipt, portion, "proposed_pool_contribution")
    service._link_once(service.receipt, dest, "proposed_destination_tube")
    if prior:
        service._link_once(service.receipt, prior, "proposed_pool_top_off")
    if request.get("pilot_workset_euid"):
        service._edge(service.workset, service.receipt, "member_of")
    return {
        "proposal_euid": service.receipt.euid,
        "proposal_euid_spec_version": binding_spec_version(
            service.receipt.euid_spec_version
        ),
        "proposal_digest": version,
        "decision_input": data,
        "selection": physical_selection(request),
        "policy_scope": scope,
        "rule_pin": entry["rule_pin"],
        "approval_evidence": entry["approval_evidence"],
        "operator": service.email,
        "prepared_at": service.receipt.created_dt.isoformat(),
    }


def decision_for(service, proposal):
    edges = service._lineages_from_parent(proposal, "pool_proposal_decided")
    if len(edges) > 1:
        raise ValueError("The proposal has conflicting native decision receipts")
    return (
        record(service, edges[0].child_instance.euid, "record_pool_decision")[1]
        if edges
        else None
    )


def register_origin(service, request):
    proposal, prepared = record(
        service, request["proposal_euid"], "prepare_pool_proposal"
    )
    service._edge(proposal, service.receipt, "requested_pool_proposal")
    if request.get("context_euid"):
        service._edge(
            service.receipt,
            service._require(request["context_euid"]),
            "requesting_plan_picker",
        )
    if request.get("pooling_demand_euids"):
        from bloom_lims.domain.pooling_queue import PROPOSED, validate_selection

        selection = {**prepared["selection"], "purpose": request["purpose"]}
        for demand in validate_selection(
            service, selection, request["pooling_demand_euids"]
        ):
            service._link_once(demand, proposal, PROPOSED)
    return {
        **request,
        "operator": service.email,
        "requested_at": service.receipt.created_dt.isoformat(),
    }


def proposal_view(service, euid):
    proposal, result = record(
        service, euid, ("prepare_pool_proposal", "prepare_demux_proposal")
    )
    verdict = decision_for(service, proposal)
    if verdict:
        approval = verdict["approval_evidence"]
    else:
        try:
            entry = proposal_approval(result, proposal.tenant_id)
            approval = entry["approval_evidence"] if entry else None
        except ValueError:
            # Approvals for unrelated releases cannot promote a historical draft.
            approval = None
    status = (
        "evaluated"
        if verdict
        else ("awaiting_evaluation" if approval else "awaiting_approval")
    )
    return {
        **result,
        "tenant_id": str(proposal.tenant_id),
        "proposal_euid_spec_version": binding_spec_version(proposal.euid_spec_version),
        "status": status,
        "decision": verdict,
        "ready": bool(
            verdict
            and verdict["outcome"] == "PASS"
            and not result["decision_input"]["structural_issues"]
        ),
        "origins": [
            properties(edge.child_instance)["result"]
            for edge in service._lineages_from_parent(
                proposal, "requested_pool_proposal"
            )
        ],
        "decision_receipt_euid": verdict["decision_receipt_euid"] if verdict else None,
        "outcome": verdict["outcome"] if verdict else None,
        "findings": verdict["findings"] if verdict else [],
        "approval_evidence": approval,
    }


def save_decision(service, request):
    obj, proposed = record(
        service,
        request["proposal_euid"],
        ("prepare_pool_proposal", "prepare_demux_proposal"),
    )
    lock_records(service.session, [obj])
    if proposed["policy_scope"] != LAB_POOL_RULE_SCOPE:
        raise PermissionError(
            "A new physical pool decision requires the lab-approved scope"
        )
    if (
        request["proposal_digest"] != proposed["proposal_digest"]
        or proposed["rule_pin"] != request["rule_pin"]
    ):
        raise RevisionConflict(
            "The decision does not identify this proposal digest and exact rule release"
        )
    entry = proposal_approval(proposed, obj.tenant_id)
    approval = entry["approval_evidence"] if entry else None
    if not approval or approval != request["approval_evidence"]:
        raise PermissionError(
            "This scope and exact rule release require their recorded approval evidence"
        )
    invoked = request["rule_invocation"]
    if (invoked["key"], invoked["release"]) != (
        proposed["rule_pin"]["rule_key"],
        proposed["rule_pin"]["release"],
    ):
        raise RevisionConflict(
            "The internal invocation must belong to this proposal's exact key and release"
        )
    if (
        request["evidence"]["object_kind"] != "file"
        or request["approval_evidence"]["object_kind"] != "file"
        or request["evidence"] == request["approval_evidence"]
    ):
        raise ValueError("Record separate pinned evaluation and approval files")
    if request["outcome"] == "PASS" and (
        proposed["decision_input"]["structural_issues"]
        or not proposed["decision_input"]["members"]
    ):
        raise ValueError("A decision cannot authorize an unresolved physical pool")
    service._edge(obj, service.receipt, "pool_proposal_decided")
    service._dewey_evidence(
        service.receipt, request["evidence"], "pool_rule_evaluation"
    )
    service._dewey_evidence(service.receipt, approval, "pool_rule_approval")
    for field, kind in (
        ("invocation_euid", "rule-invocation"),
        ("release_euid", "rule-release"),
    ):
        service.attach_reference(
            {
                "source_euid": service.receipt.euid,
                "service_id": "ekman-flow",
                "object_kind": kind,
                "target_euid": invoked[field],
                "target_euid_spec_version": invoked["euid_spec_versions"][
                    invoked[field]
                ],
                "target_tenant_id": invoked["tenant_id"],
                "relationship_type": "pool_" + kind.replace("-", "_"),
                "assertion_authority": "bloom.pool-rules/v2",
                "source_evidence": request["evaluation_id"],
            }
        )
    return {
        **request,
        "decision_receipt_euid": service.receipt.euid,
        "decision_receipt_euid_spec_version": binding_spec_version(
            service.receipt.euid_spec_version
        ),
        "provider_principal": service.pool_provider,
        "recorded_at": service.receipt.created_dt.isoformat(),
        "policy_scope": proposed["policy_scope"],
    }


def admission(service, request, facts, holders):
    if not request.get("proposal_euid") or not request.get("decision_receipt_euid"):
        raise ValueError(
            "A sequencing pool requires its exact proposal and a provider-issued decision"
        )
    proposal, result = record(
        service, request["proposal_euid"], "prepare_pool_proposal"
    )
    lock_records(service.session, [proposal])
    verdict = decision_for(service, proposal)
    if (
        not verdict
        or verdict["decision_receipt_euid"] != request["decision_receipt_euid"]
        or verdict["outcome"] != "PASS"
    ):
        raise ValueError(
            "A passing, authorized decision for the selected proposal is required"
        )
    data, current = snapshot(
        request, facts, holders, result["policy_scope"], result["rule_pin"]
    )
    if current != result["proposal_digest"] or data["structural_issues"]:
        raise RevisionConflict(
            "The complete pool state differs from the decision. Prepare and evaluate a fresh proposal."
        )
    completed = service._lineages_from_parent(proposal, "admitted_pool_proposal")
    if completed:
        raise RevisionConflict(
            "This proposal already has a physical pool completion; use the original operation receipt"
        )
    decision, _ = record(
        service, verdict["decision_receipt_euid"], "record_pool_decision"
    )
    service._edge(proposal, service.receipt, "admitted_pool_proposal")
    service._edge(decision, service.receipt, "authorized_pool_commit")
    apply_guarded_fields(
        service.session,
        proposal,
        {"bstatus": "materialized"},
        expected_revision=proposal.record_revision,
    )
    return {
        "proposal_euid": proposal.euid,
        "proposal_digest": current,
        "decision_receipt_euid": decision.euid,
        "rule_pin": result["rule_pin"],
    }


def pending(service, after_uid, limit):
    model = generic_instance
    edge = generic_instance_lineage
    origin = aliased(generic_instance)
    live_edge = (
        *service._scope(edge),
        edge.is_deleted.is_(False),
        edge.parent_instance_uid == model.uid,
    )
    decided = exists(
        select(1).where(*live_edge, edge.relationship_type == "pool_proposal_decided")
    )
    standalone = exists(
        select(1)
        .select_from(edge)
        .join(origin, origin.uid == edge.child_instance_uid)
        .where(
            *live_edge,
            edge.relationship_type == "requested_pool_proposal",
            *service._scope(origin),
            origin.json_addl["properties"]["result"]["origin"].as_string()
            == "standalone",
        )
    )
    rows = service.session.scalars(
        select(model)
        .where(
            *service._scope(model),
            model.is_deleted.is_(False),
            model.uid > after_uid,
            model.template_uid == service.template(RECEIPT_TEMPLATE).uid,
            model.json_addl["properties"]["command"]["method"].as_string()
            == "prepare_pool_proposal",
            ~decided,
            standalone,
        )
        .order_by(model.uid)
        .limit(limit + 1)
    ).all()
    page = rows[:limit]
    return {
        "items": [proposal_view(service, row.euid) for row in page],
        "next_after_uid": page[-1].uid if len(rows) > limit else None,
    }


def demux_input(service, scope, policy_scope, pin):
    from bloom_lims.domain.forecast_scope import check_pool_audience
    from bloom_lims.domain.library_pool import assess_members

    if policy_scope != LAB_POOL_RULE_SCOPE:
        raise PermissionError(
            "A new demultiplexing decision requires the lab-approved scope"
        )

    pools = [service._require(k) for k in sorted(scope["pool_material_euids"])]
    if not pools or len({p.euid for p in pools}) != len(pools):
        raise ValueError("Select each physical pool once")
    platform = properties(pools[0]).get("platform")
    if any(
        not is_sequencing_pool(p) or properties(p).get("platform") != platform
        for p in pools
    ):
        raise ValueError("Select physical sequencing pools of the same platform")
    members = {}
    structures = []
    snapshots = []
    for pool in pools:
        check_pool_audience(service, pool, None)
        facts = assess_members(service, platform, [], prior=pool)
        structures.extend(facts["issues"])
        snapshots.append(
            {"pool_euid": pool.euid, "pool_revision": pool.record_revision}
        )
        for member in facts["members"]:
            m = members.setdefault(
                member["library_euid"],
                {**member, "demux_scope": scope["demux_scope"], "contributions": []},
            )
            m["contributions"].extend(
                {**c, "pool_euid": pool.euid} for c in member["contributions"]
            )
    data = {
        "contract": "bloom.whole-pool-input/v1",
        "purpose": "common_demultiplexing_scope",
        "platform": platform,
        "pool_kind": "sequencing",
        "demux_scope": scope["demux_scope"],
        "members": [members[k] for k in sorted(members)],
        "structural_issues": structures,
        "scope_pools": snapshots,
        "excluded_library_euids": sorted(scope.get("excluded_library_euids", [])),
    }
    return data, digest(
        {"decision_input": data, "rule_pin": pin, "policy_scope": policy_scope}
    )


def demux_proposal(service, request):
    scope, entry = entry_for(request["policy_scope"], request["rule_pin"])
    data, version = demux_input(service, request["scope"], scope, entry["rule_pin"])
    if request["requested_digest"] != version:
        raise RevisionConflict(
            "A selected physical pool changed before the shared scope was recorded"
        )
    for row in data["scope_pools"]:
        service._edge(
            service.receipt,
            service._require(row["pool_euid"]),
            "proposed_demultiplexing_pool",
        )
    return {
        "proposal_euid": service.receipt.euid,
        "proposal_euid_spec_version": binding_spec_version(
            service.receipt.euid_spec_version
        ),
        "proposal_digest": version,
        "decision_input": data,
        "selection": request["scope"],
        "policy_scope": scope,
        "rule_pin": entry["rule_pin"],
        "approval_evidence": entry["approval_evidence"],
        "operator": service.email,
        "prepared_at": service.receipt.created_dt.isoformat(),
    }


def admit_demux(service, request):
    if not request.get("proposal_euid") or not request.get("decision_receipt_euid"):
        raise ValueError(
            "A shared demultiplexing scope needs a decision on the combined physical pools"
        )
    p, proposal = record(service, request["proposal_euid"], "prepare_demux_proposal")
    data, version = demux_input(
        service, request["scope"], proposal["policy_scope"], proposal["rule_pin"]
    )
    v = decision_for(service, p)
    if not (
        v
        and v["outcome"] == "PASS"
        and v["decision_receipt_euid"] == request["decision_receipt_euid"]
        and not data["structural_issues"]
        and version == proposal["proposal_digest"]
    ):
        raise ValueError(
            "A passing combined-scope decision must cover the current physical members"
        )
    service._edge(service.receipt, p, "uses_common_demux_proposal")
    service._edge(
        service.receipt,
        service._require(v["decision_receipt_euid"]),
        "uses_common_demux_decision",
    )
    return {
        "proposal_euid": p.euid,
        "decision_receipt_euid": v["decision_receipt_euid"],
        "proposal_digest": version,
        "rule_pin": proposal["rule_pin"],
    }
