"""Operator stock, assignment and pool operations using the shared labware writer."""

import os
from typing import Literal

from daylily_tapdb.revisions import RevisionConflict
from fastapi import APIRouter, Depends, HTTPException, Query

from bloom_lims.api.v1.bench import is_plan_service
from bloom_lims.api.v1.dependencies import APIUser, require_read, require_write
from bloom_lims.api.v1.labware import action, service_for
from bloom_lims.auth.rbac import ENABLE_ATLAS_API_GROUP
from bloom_lims.domain import forecast_scope, pool_policy, pooling_queue
from bloom_lims.domain.index_stock import IndexStockService, parse_map, scoped_key
from bloom_lims.domain.labware import HOLD, properties
from bloom_lims.domain.library_pool import assess_members, selection
from bloom_lims.domain.shared_stock import use_evidence
from bloom_lims.integrations.workflow_actions import WorkflowInbox
from bloom_lims.schemas.index_stock import (
    ApplyStock,
    ComposePool,
    ContextChoice,
    DecisionResult,
    PlanContext,
    PlateSelection,
    PoolClaim,
    PoolDraw,
    PoolingDemand,
    PoolPreview,
    PoolProposal,
    PoolRelease,
    ScopeProposal,
    StockCopies,
    StockMap,
)

router = APIRouter(tags=["Sequencing index stock and library pooling"])
reads = APIRouter(prefix="/labware")
writes = APIRouter(prefix="/lab-actions/labware")


@reads.post("/index-stock/preview")
def preview_map(payload: StockMap, user: APIUser = Depends(require_read)):
    with service_for(user):
        return parse_map(payload.model_dump(mode="json"))


@writes.post("/index-stock/maps")
def register_map(payload: StockMap, user: APIUser = Depends(require_write)):
    body = payload.model_dump(mode="json")
    key = scoped_key(
        "map",
        payload.platform,
        payload.namespace,
        payload.catalog_name,
        payload.revision,
    )
    with service_for(
        user, operation_key=key, service_class=IndexStockService
    ) as service:
        return service.execute(
            "register_index_map",
            body,
            operation_key=key,
            operation="Publish an index stock map",
        )


@writes.post("/index-stock/copies")
def create_copies(payload: StockCopies, user: APIUser = Depends(require_write)):
    return action("make_index_stock", payload, user, service_class=IndexStockService)


@reads.post("/index-stock/resolve")
def resolve_plate(payload: PlateSelection, user: APIUser = Depends(require_read)):
    with service_for(user, service_class=IndexStockService) as service:
        return service.resolve_stock(payload.plate.model_dump())


@reads.get("/index-stock/maps/{euid}")
def get_map(euid: str, user: APIUser = Depends(require_read)):
    from bloom_lims.domain.index_stock import map_result

    with service_for(user) as service:
        return map_result(service, euid)[1]


@writes.post("/index-stock/assignments")
def assign(payload: ApplyStock, user: APIUser = Depends(require_write)):
    return action(
        "assign_stock_indexes", payload, user, service_class=IndexStockService
    )


@reads.get("/index-stock/uses/{euid}")
def shared_use(euid: str, user: APIUser = Depends(require_read)):
    """Read a single actual use of an independently prepared plate."""
    with service_for(user, service_class=IndexStockService) as service:
        return use_evidence(service, euid)


@reads.get("/libraries/{euid}/pool-readiness")
def readiness(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        obj = service._require(euid)
        if (obj.category, obj.type) != ("material", "library"):
            raise ValueError("Select one native library")
        return assess_members(service, properties(obj).get("platform"), [obj])


@reads.post("/pools/preview")
def preview_pool(payload: PoolPreview, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        raw = payload.model_dump(mode="json")
        facts, _, _, holders, _ = selection(service, raw)
        identity = {}
        if payload.rule_pin:
            _, version = pool_policy.snapshot(
                raw, facts, holders, pool_policy.LAB_POOL_RULE_SCOPE, raw["rule_pin"]
            )
            identity = {
                "tenant_id": str(service.tenant_id),
                "proposal_digest": version,
                "rule_pin": raw["rule_pin"],
            }
        return {
            **facts,
            **identity,
            "structural_ready": facts["ready"],
            "ready": False,
            "status": "proposal_required",
        }


@reads.get("/pools/policy")
def policy(user: APIUser = Depends(require_read)):
    return pool_policy.policy_registry()


@reads.get("/pools/tubes/{euid}")
def tube_membership(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        tube = service._holder(euid)
        if tube.type != "tube":
            raise ValueError("Select the scanned physical pool tube")
        edges = service._lineages_from_parent(tube, HOLD)
        if not edges:
            return {
                "destination_tube_euid": tube.euid,
                "pool_euid": None,
                "pool_revision": None,
                "platform": None,
                "members": [],
                "issues": [],
            }
        pool = service._content(tube)
        if pool.type != "pool":
            raise ValueError("The tube already contains other material")
        facts = assess_members(
            service, properties(pool).get("platform"), [], prior=pool
        )
        return {
            **facts,
            "destination_tube_euid": tube.euid,
            "pool_euid": pool.euid,
            "pool_revision": pool.record_revision,
        }


@writes.post("/pools/proposals")
def propose(payload: PoolProposal, user: APIUser = Depends(require_write)):
    if (
        payload.origin == "ekman"
        and not payload.context_euid
        and not is_plan_service(user)
    ):
        raise HTTPException(
            403, "Ekman origin requires the designated Plan integration principal"
        )
    raw = payload.model_dump(mode="json")
    with service_for(user, service_class=IndexStockService) as service:
        if payload.context_euid:
            from bloom_lims.domain.plan_picker import view

            ctx = view(service, payload.context_euid)
            if (
                payload.origin != "ekman"
                or ctx["stage"] != "pool"
                or ctx["platform"] != payload.platform
                or (payload.plan_id is not None and payload.plan_id != ctx["plan_id"])
            ):
                raise ValueError("The selection does not belong to this Plan activity")
            captured = ctx["selection"].get("pool")

            def equivalent(key):
                if key in {"source_well_euids", "pooling_demand_euids"}:
                    return sorted(captured.get(key, [])) == sorted(raw.get(key, []))
                return captured.get(key) == raw.get(key)

            if captured is None or not all(
                equivalent(k)
                for k in (
                    *pool_policy.SELECTION,
                    "proposed_amounts",
                    "purpose",
                    "pooling_demand_euids",
                    "work_scope",
                    "pilot_workset_euid",
                )
            ):
                raise RevisionConflict(
                    "Save this exact selection through the Plan picker before preparing its proposal"
                )
            raw["plan_id"] = ctx["plan_id"]
        scope = payload.policy_scope
        pin = raw.get("rule_pin") or pool_policy.entry_for(scope)[1]["rule_pin"]
        facts, _, _, holders, _ = selection(service, raw)
        _, version = pool_policy.snapshot(raw, facts, holders, scope, pin)
        _, entry = pool_policy.entry_for(
            scope, pin, tenant_id=service.tenant_id, proposal_digest=version
        )
        body = pool_policy.physical_selection(raw)
        body.update(
            source_well_euids=sorted(body["source_well_euids"]),
            policy_scope=scope,
            rule_pin=entry["rule_pin"],
        )
    key = scoped_key("pool-proposal", version)
    with service_for(
        user, operation_key=key, service_class=IndexStockService
    ) as service:
        body["requested_digest"] = version
        result = service.execute(
            "prepare_pool_proposal",
            body,
            operation_key=key,
            operation="Prepare physical pool proposal",
            workset_euid=payload.pilot_workset_euid,
        )
    context = {
        "proposal_euid": result["proposal_euid"],
        "origin": payload.origin,
        "plan_id": raw.get("plan_id"),
        "context_euid": payload.context_euid,
        "purpose": raw.get("purpose"),
        "pooling_demand_euids": sorted(raw.get("pooling_demand_euids", [])),
    }
    if payload.pilot_workset_euid:
        context.update(
            work_scope=payload.work_scope, pilot_workset_euid=payload.pilot_workset_euid
        )
    request_key = scoped_key(
        "proposal-origin",
        result["proposal_euid"],
        payload.origin,
        raw.get("plan_id"),
        payload.context_euid,
        payload.workset_euid,
        context["purpose"],
        context["pooling_demand_euids"],
    )
    with service_for(
        user, operation_key=request_key, service_class=IndexStockService
    ) as service:
        service.execute(
            "register_pool_proposal_origin",
            context,
            operation_key=request_key,
            operation="Request physical pool proposal",
            workset_euid=payload.workset_euid,
        )
    with service_for(user) as service:
        return pool_policy.proposal_view(service, result["proposal_euid"])


@reads.get("/pools/pending-decisions")
def pending_proposals(
    after_uid: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    user: APIUser = Depends(require_read),
):
    with service_for(user) as service:
        return pool_policy.pending(service, after_uid, limit)


@writes.post("/pools/scope-proposals")
def common_demux(payload: ScopeProposal, user: APIUser = Depends(require_write)):
    raw = payload.model_dump(mode="json")
    with service_for(user) as service:
        scope, entry = pool_policy.entry_for(payload.policy_scope, raw.get("rule_pin"))
        _, version = pool_policy.demux_input(
            service, raw["scope"], scope, entry["rule_pin"]
        )
    key = scoped_key("demux-proposal", version)
    with service_for(
        user, operation_key=key, service_class=IndexStockService
    ) as service:
        inputs = {
            **raw["scope"],
            "pool_material_euids": sorted(raw["scope"]["pool_material_euids"]),
            "excluded_library_euids": sorted(raw["scope"]["excluded_library_euids"]),
        }
        return service.execute(
            "prepare_demux_proposal",
            {
                "scope": inputs,
                "policy_scope": scope,
                "rule_pin": entry["rule_pin"],
                "requested_digest": version,
            },
            operation_key=key,
            operation="Propose common demultiplexing scope",
        )


@reads.get("/pools/proposals/{euid}")
def inspect_proposal(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return pool_policy.proposal_view(service, euid)


@writes.post("/pools/proposals/{euid}/evaluate")
def evaluate(euid: str, user: APIUser = Depends(require_write)):
    from bloom_lims.decisions.pool_indexes.provider import (
        evaluate_proposal,
        report_decision_outcomes,
    )

    with service_for(user) as service:
        proposal = pool_policy.proposal_view(service, euid)
    if proposal["decision"]:
        if proposal["decision"].get("rule_invocation"):
            proposal["rule_outcome_links"] = report_decision_outcomes(
                proposal["decision"]
            )
        return proposal
    if proposal["status"] == "awaiting_approval":
        return proposal

    result = evaluate_proposal(proposal)
    with service_for(user) as service:
        view = pool_policy.proposal_view(service, euid)
    if not view["decision"]:
        view["status"] = result["status"]
        if result.get("provider_reason"):
            view["provider_reason"] = result["provider_reason"]
    elif result.get("native_result"):
        view["rule_outcome_links"] = result["rule_outcome_links"]
    return view


@writes.post("/pools/decision-results")
def record_decision(payload: DecisionResult, user: APIUser = Depends(require_write)):
    principal = os.environ.get("BLOOM_POOL_DECISION_PRINCIPAL_EUID")
    if not (
        principal
        and user.is_token_authenticated
        and user.is_service_account
        and user.user_id == principal
        and ENABLE_ATLAS_API_GROUP in user.groups
    ):
        raise HTTPException(
            403,
            "Only the configured authenticated pool decision provider can record an evaluation",
        )
    key = scoped_key(
        "pool-decision",
        payload.proposal_euid,
        payload.proposal_digest,
        payload.rule_pin.model_dump(mode="json"),
    )
    with service_for(
        user, operation_key=key, service_class=IndexStockService
    ) as service:
        service.pool_provider = principal
        return service.execute(
            "record_pool_decision",
            payload.model_dump(mode="json"),
            operation_key=key,
            operation="Record versioned pool index decision",
        )


@writes.post("/pools/compose")
def compose_pool(payload: ComposePool, user: APIUser = Depends(require_write)):
    return action(
        "compose_library_pool", payload, user, service_class=IndexStockService
    )


@writes.post("/bench/pooling-demands")
def request_pooling(payload: PoolingDemand, user: APIUser = Depends(require_write)):
    if payload.origin == "plan" and not is_plan_service(user):
        raise HTTPException(
            403, "Plan pooling requests require the authenticated Plan integration"
        )
    key = scoped_key("pooling-demand", payload.work_key)
    inbox = (
        WorkflowInbox.for_action(payload.workflow_action.euid)
        if payload.workflow_action
        else None
    )
    authorization = inbox.read() if inbox else None
    body = payload.model_dump(
        mode="json", exclude={"operation_key", "operation", "workset_euid"}
    )
    with service_for(
        user, operation_key=key, service_class=IndexStockService
    ) as service:
        service.bench_actor_id = user.user_id
        service.supplemental_action = authorization
        result = service.execute(
            "request_pooling",
            body,
            operation_key=key,
            operation="Request physical library pooling",
            workset_euid=payload.workset_euid,
        )
        demand = pooling_queue.row(
            service,
            result["demand_euid"],
            payload.work_scope,
            payload.pilot_workset_euid,
        )
    if inbox:
        # Only the committed native request is acknowledged. Replaying the same
        # action recovers the receipt and retries delivery with the original key.
        demand["workflow_acknowledgement"] = inbox.acknowledge(result)
    return demand


@reads.get("/bench/pooling-scopes")
def pooling_scopes(user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return forecast_scope.scopes(service)


@reads.get("/bench/pooling-demands/by-key")
def pooling_by_key(
    work_key: str,
    work_scope: Literal["ordinary", "pilot-exercise"] = "ordinary",
    pilot_workset_euid: str | None = None,
    user: APIUser = Depends(require_read),
):
    with service_for(user) as service:
        service.bench_actor_id = user.user_id
        return pooling_queue.by_key(service, work_key, work_scope, pilot_workset_euid)


@reads.get("/bench/pooling-demands/{euid}")
def pooling_demand(
    euid: str,
    work_scope: Literal["ordinary", "pilot-exercise"] = "ordinary",
    pilot_workset_euid: str | None = None,
    user: APIUser = Depends(require_read),
):
    with service_for(user) as service:
        service.bench_actor_id = user.user_id
        return pooling_queue.row(service, euid, work_scope, pilot_workset_euid)


@reads.get("/bench/pooling-queue")
def queue(
    platform: Literal["ILMN", "ONT", "ULTIMA"] | None = None,
    request_kind: Literal["initial", "top_off", "repool", "resequencing"] | None = None,
    state: Literal["open", "fulfilled", "all"] = "open",
    work_scope: Literal["ordinary", "pilot-exercise"] = "ordinary",
    pilot_workset_euid: str | None = None,
    cursor: int | None = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=200),
    user: APIUser = Depends(require_read),
):
    with service_for(user) as service:
        service.bench_actor_id = user.user_id
        return pooling_queue.list_queue(
            service,
            platform=platform,
            state=state,
            cursor=cursor,
            limit=limit,
            work_scope=work_scope,
            pilot_workset_euid=pilot_workset_euid,
            request_kind=request_kind,
        )


def change_pooling_claim(euid, payload, user, method):
    with service_for(
        user, operation_key=payload.operation_key, service_class=IndexStockService
    ) as service:
        service.bench_actor_id = user.user_id
        receipt = service.execute(
            method,
            {
                "demand_euid": euid,
                "actor_euid": user.user_id,
                **payload.model_dump(
                    mode="json",
                    include={
                        "work_scope",
                        "pilot_workset_euid",
                        "claim_kind",
                        "claim_euid",
                    },
                ),
            },
            operation_key=payload.operation_key,
            operation=payload.operation,
            workset_euid=payload.workset_euid,
        )
        return {
            **pooling_queue.row(
                service, euid, payload.work_scope, payload.pilot_workset_euid
            ),
            "command_receipt": receipt,
        }


@writes.post("/bench/pooling-demands/{euid}/claims")
def claim_pooling(
    euid: str, payload: PoolClaim, user: APIUser = Depends(require_write)
):
    return change_pooling_claim(euid, payload, user, "claim_pooling_demand")


@writes.post("/bench/pooling-demands/{euid}/releases")
def release_pooling(
    euid: str, payload: PoolRelease, user: APIUser = Depends(require_write)
):
    return change_pooling_claim(euid, payload, user, "release_pooling_demand")


@writes.post("/pools/draws")
def draw_pool(payload: PoolDraw, user: APIUser = Depends(require_write)):
    return action("record_pool_draw", payload, user, service_class=IndexStockService)


@reads.get("/pools/{pool_euid}/draws")
def pool_draws(
    pool_euid: str,
    run_euid: str | None = None,
    carrier_euid: str | None = None,
    user: APIUser = Depends(require_read),
):
    from bloom_lims.domain.pool_history import draws

    with service_for(user) as service:
        return {
            "draws": draws(service, service._require(pool_euid), run_euid, carrier_euid)
        }


@reads.get("/pools/{pool_euid}/historical-membership")
def history(
    pool_euid: str,
    run_euid: str | None = None,
    as_of: str | None = None,
    carrier_euid: str | None = None,
    user: APIUser = Depends(require_read),
):
    from datetime import datetime

    from bloom_lims.domain.pool_history import ancestry_at, historic_members

    with service_for(user) as service:
        pool = service._require(pool_euid)
        if bool(run_euid) == bool(as_of) or (carrier_euid and not run_euid):
            raise ValueError(
                "Select one known run or supply one documented timestamp with a timezone"
            )
        if run_euid:
            return historic_members(
                service, pool, service._require(run_euid), carrier_euid
            )
        timestamp = datetime.fromisoformat(as_of)
        if timestamp.tzinfo is None:
            raise ValueError("Historical membership requires an explicit timezone")
        return ancestry_at(service, pool, timestamp)


@reads.get("/libraries/{euid}/pools")
def library_pools(
    euid: str, run_euid: str | None = None, user: APIUser = Depends(require_read)
):
    from bloom_lims.domain.pool_history import pools_for_library

    with service_for(user) as service:
        return pools_for_library(service, service._require(euid), run_euid)


@reads.get("/libraries/{euid}/run-evidence")
def library_run_evidence(
    euid: str,
    run_euid: str | None = None,
    carrier_euid: str | None = None,
    user: APIUser = Depends(require_read),
):
    from bloom_lims.domain.pool_history import run_evidence

    with service_for(user) as service:
        return run_evidence(service, service._require(euid), run_euid, carrier_euid)


@reads.get("/libraries/{euid}/forecast-scope")
def library_forecast_scope(
    euid: str,
    run_euid: str,
    workset_euid: str | None = None,
    carrier_euid: str | None = None,
    user: APIUser = Depends(require_read),
):
    with service_for(user) as service:
        return forecast_scope.forecast_scope(
            service, service._require(euid), run_euid, workset_euid, carrier_euid
        )


@writes.post("/bench/plan-contexts")
def open_plan_context(payload: PlanContext, user: APIUser = Depends(require_write)):
    if not is_plan_service(user):
        raise HTTPException(
            403,
            "Use the authenticated Plan integration to establish a physical picker context",
        )
    key = scoped_key("plan-picker", payload.plan_id, payload.activity_key)
    with service_for(
        user, operation_key=key, service_class=IndexStockService
    ) as service:
        result = service.execute(
            "create_plan_picker",
            payload.model_dump(mode="json"),
            operation_key=key,
            operation="Create Plan physical work context",
            workset_euid=payload.pilot_workset_euid,
        )
    return plan_context(result["context_euid"], user)


@reads.get("/bench/plan-contexts/{euid}")
def plan_context(euid: str, user: APIUser = Depends(require_read)):
    from bloom_lims.domain.bench import BenchService
    from bloom_lims.domain.plan_picker import screening_scopes, view
    from bloom_lims.domain.pool_history import pools_for_library

    with service_for(user, service_class=BenchService) as service:
        result = view(service, euid)
        result["candidates"] = {"pools": []}
        if result["activity_key"] == "ontReferenceScreen":
            result["candidates"]["screening_scopes"] = screening_scopes(service, result)
        elif result["bench_item_euid"]:
            row = service.item(result["bench_item_euid"])
            if row["stage"] == "library_prep" and row.get("output_material_euid"):
                result["candidates"] = pools_for_library(
                    service, service._require(row["output_material_euid"])
                )
        if result.get("pooling_demand_euid"):
            service.bench_actor_id = user.user_id
            result["candidates"]["pooling_demand"] = pooling_queue.row(
                service,
                result["pooling_demand_euid"],
                result["work_scope"],
                result["pilot_workset_euid"],
            )
        return result


@writes.post("/bench/plan-contexts/{euid}/selections")
def choose(euid: str, payload: ContextChoice, user: APIUser = Depends(require_write)):
    data = {
        "context_euid": euid,
        "expected_selection_euid": payload.expected_selection_euid,
        "selection": payload.selection.model_dump(mode="json", exclude_unset=True),
    }
    with service_for(
        user, operation_key=payload.operation_key, service_class=IndexStockService
    ) as service:
        return service.execute(
            "select_plan_items",
            data,
            operation_key=payload.operation_key,
            operation=payload.operation,
            workset_euid=payload.workset_euid,
        )


router.include_router(reads)
router.include_router(writes)
