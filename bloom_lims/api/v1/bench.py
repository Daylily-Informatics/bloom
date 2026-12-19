"""Bloom bench queue reads and physical operator actions."""

import os
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime

from bloom_lims.api.v1.dependencies import (
    APIUser,
    require_admin,
    require_read,
    require_write,
)
from bloom_lims.api.v1.labware import action, service_for
from bloom_lims.api.v1.observed_runs import owy_registrar
from bloom_lims.auth.rbac import ENABLE_ATLAS_API_GROUP
from bloom_lims.domain import bench_fulfillment as fulfillment
from bloom_lims.domain.bench import BenchService
from bloom_lims.schemas.bench import (
    BenchBatch,
    BenchBatchEvent,
    BenchClaim,
    BenchCompletion,
    BenchItemAction,
    BenchItemRequest,
    BenchPickSheet,
    BenchQuantInput,
    BenchRelease,
    BenchScan,
    BenchTransfer,
    BenchTubeQuantInput,
    Origin,
    Platform,
    QueueDefinition,
    QueueSelection,
    RecordBenchScan,
    RetireQueue,
    Stage,
    State,
    VerificationAttestation,
)
from bloom_lims.schemas.bench_fulfillment import (
    AdoptPlan,
    CancelPick,
    ChooseSource,
    DestructionDecision,
    ExitTube,
    HeldPortion,
    LibraryViability,
    MeasurePortion,
    PromoteSource,
    RetrievePortion,
    ReworkRequest,
    RunChronology,
    StorageRack,
    StorePortion,
    VerifiedPick,
)
from bloom_lims.schemas.labware import IndexRequest, TransferRequest

router = APIRouter(tags=["Physical bench work"])
reads = APIRouter(prefix="/labware/bench")
writes = APIRouter(prefix="/lab-actions/labware/bench")


def is_bench_service(user, principal_setting):
    principal = os.environ.get(principal_setting)
    return bool(
        principal
        and user.is_token_authenticated
        and user.is_service_account
        and user.user_id == principal
        and ENABLE_ATLAS_API_GROUP in user.groups
    )


def is_plan_service(user):
    return is_bench_service(user, "BLOOM_BENCH_PLAN_PRINCIPAL_EUID")


def perform(method, payload, user):
    if (
        method in {"request_quant_start", "request_extraction_start", "withdraw_pick"}
        and user.is_service_account
    ):
        raise HTTPException(
            403, "This verified bench decision requires an authenticated operator"
        )
    data = payload.model_dump(mode="json")
    key = data.pop("operation_key")
    name = data.pop("operation")
    workset = data.pop("workset_euid")
    if method in {
        "select_bench_queue",
        "publish_bench_queue",
        "retire_bench_queue",
        "claim_bench",
        "release_bench",
    }:
        data["principal"] = user.user_id
    if method == "enqueue_bench" and data["origin"] == "atlas_receiving":
        raise HTTPException(400, "Use the verified receiving plate quant handoff")
    if (
        method == "enqueue_bench"
        and data["origin"] == "plan"
        and not is_plan_service(user)
    ):
        raise HTTPException(
            403,
            "Plan work must be published by the designated Atlas integration principal",
        )
    if (
        method == "enqueue_bench"
        and data["origin"] != "plan"
        and any(
            data.get(k)
            for k in (
                "plan_id",
                "atlas_test_euid",
                "atlas_verification_euid",
                "atlas_commercial_signed_review_euid",
            )
        )
    ):
        raise HTTPException(
            400,
            "Manual entries may cite a local BioSpecimen. Plan and accepted-Test assertions require the designated integration",
        )
    correction = (
        data["reason"]
        if method == "record_batch_event" and data.get("supersedes_event_euid")
        else None
    )
    with service_for(
        user,
        operation_key=key,
        correction_reason=correction,
        service_class=BenchService,
    ) as service:
        service.bench_actor_id = user.user_id
        service.bench_plan_actor = is_plan_service(user)
        return service.execute(
            method, data, operation_key=key, operation=name, workset_euid=workset
        )


@reads.get("/queues")
def queues(stage: Stage | None = None, user: APIUser = Depends(require_read)):
    """List the current authorized physical worklists with their exact criteria."""
    with service_for(user, service_class=BenchService) as service:
        return {"queues": service.queue_definitions(stage)}


@writes.post("/queues")
def create_queue(payload: QueueDefinition, user: APIUser = Depends(require_admin)):
    return perform("publish_bench_queue", payload, user)


@writes.post("/queue-retirements")
def retire_queue(payload: RetireQueue, user: APIUser = Depends(require_admin)):
    return perform("retire_bench_queue", payload, user)


@writes.post("/queue-assignments")
def select_queue(payload: QueueSelection, user: APIUser = Depends(require_write)):
    """Select once, deliberately change the selection or withdraw it."""
    return perform("select_bench_queue", payload, user)


@reads.get("/items/{item_euid}/queues")
def item_queues(item_euid: str, user: APIUser = Depends(require_read)):
    with service_for(user, service_class=BenchService) as service:
        return service.item_queues(item_euid)


@reads.get("/queue-status")
def queue_status(
    item_euid: str = Query(min_length=1),
    workflow_task_id: str = Query(min_length=1, max_length=250, pattern=r"^\S+$"),
    user: APIUser = Depends(require_read),
):
    """Return one signed Test member's queue evidence for its recorded Ekman task."""
    with service_for(user, service_class=BenchService) as service:
        return service.queue_status(item_euid, workflow_task_id)


@reads.get("/batches")
def batches(
    stage: Stage | None = None,
    station: str | None = Query(default=None, min_length=1),
    operator: str | None = Query(default=None, min_length=1),
    since: AwareDatetime | None = None,
    until: AwareDatetime | None = None,
    atlas_test_tenant_id: UUID | None = None,
    atlas_test_euid: str | None = Query(default=None, min_length=1),
    processed_only: bool = False,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    user: APIUser = Depends(require_read),
):
    """Filter rosters. Time, operator and actual-work filters apply to the same event."""
    with service_for(user, service_class=BenchService) as service:
        return service.batches(
            stage=stage,
            station=station,
            operator=operator,
            since=since,
            until=until,
            test_tenant=atlas_test_tenant_id,
            test=atlas_test_euid,
            processed_only=processed_only,
            cursor=cursor,
            limit=limit,
        )


@reads.get("/batches/{euid}")
def batch_detail(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user, service_class=BenchService) as service:
        return service.batch(euid)


@reads.post("/batch-scans/preview")
def preview_batch_scan(payload: BenchScan, user: APIUser = Depends(require_read)):
    """Resolve exactly one physical scan in this tenant without recording a receipt."""
    with service_for(user, service_class=BenchService) as service:
        return service.batch_scan(payload.model_dump(mode="json"))


@writes.post("/batch-scans")
def record_batch_scan(payload: RecordBenchScan, user: APIUser = Depends(require_write)):
    """Retain a scan, including ambiguous and unmatched observations, without claiming work."""
    return perform("record_batch_scan", payload, user)


@reads.get("/batch-events/{event_euid}")
def batch_observation(event_euid: str, user: APIUser = Depends(require_read)):
    """Read one owner observation with its binding and any correction."""
    with service_for(user, service_class=BenchService) as service:
        return service.batch_event(event_euid)


@writes.post("/batches")
def open_batch(payload: BenchBatch, user: APIUser = Depends(require_write)):
    return perform("open_bench_batch", payload, user)


@writes.post("/batch-events")
def batch_event(payload: BenchBatchEvent, user: APIUser = Depends(require_write)):
    """Capture a physical observation. This never directs an Ekman transition."""
    return perform("record_batch_event", payload, user)


@reads.get("/items")
def items(
    stage: Stage | None = None,
    platform: Platform | None = None,
    state: State | None = None,
    origin: Origin | None = None,
    queue_euid: str | None = Query(default=None, min_length=1),
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    user: APIUser = Depends(require_read),
):
    with service_for(user, service_class=BenchService) as service:
        return service.items(
            stage=stage,
            platform=platform,
            state=state,
            origin=origin,
            **({"queue_euid": queue_euid} if queue_euid else {}),
            cursor=cursor,
            limit=limit,
        )


@reads.get("/items/by-key")
def by_key(
    work_key: str = Query(min_length=1, max_length=380),
    user: APIUser = Depends(require_read),
):
    with service_for(user, service_class=BenchService) as service:
        return service.by_key(work_key)


@reads.get("/items/{euid}")
def detail(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user, service_class=BenchService) as service:
        return service.item(euid)


@reads.post("/pick-sheet")
def sheet(payload: BenchPickSheet, user: APIUser = Depends(require_read)):
    with service_for(user, service_class=BenchService) as service:
        return service.pick_sheet(payload.model_dump(mode="json"))


@writes.post("/items")
def enqueue(payload: BenchItemRequest, user: APIUser = Depends(require_write)):
    return perform("enqueue_bench", payload, user)


@writes.post("/atlas-verification-attestations")
def attest_verification(
    payload: VerificationAttestation, user: APIUser = Depends(require_write)
):
    if not is_plan_service(user):
        raise HTTPException(
            403, "Only the designated Atlas integration may attest its owner export"
        )
    return perform("attest_atlas_verification", payload, user)


@writes.post("/claims")
def claim(payload: BenchClaim, user: APIUser = Depends(require_write)):
    return perform("claim_bench", payload, user)


@writes.post("/releases")
def release(payload: BenchRelease, user: APIUser = Depends(require_write)):
    return perform("release_bench", payload, user)


@writes.post("/completions")
def complete(payload: BenchCompletion, user: APIUser = Depends(require_write)):
    return perform("complete_bench", payload, user)


@writes.post("/quant-inputs")
def quant_input(
    payload: BenchQuantInput | BenchTubeQuantInput,
    user: APIUser = Depends(require_write),
):
    return perform("select_quant_input", payload, user)


@writes.post("/quant-acknowledgements")
def acknowledge_quant(payload: BenchItemAction, user: APIUser = Depends(require_write)):
    return perform("acknowledge_quant", payload, user)


@writes.post("/transfers")
def physical_transfer(payload: BenchTransfer, user: APIUser = Depends(require_write)):
    request = payload.model_dump(mode="json")
    if payload.stock_plate is None and payload.stock_well is None:
        request.pop("stock_plate")
        request.pop("stock_well")
    elif (
        payload.stock_plate is None
        or not payload.stock_well
        or payload.reagent_well_euid
    ):
        raise HTTPException(
            422,
            "Select a stock plate and its well together, or an individual reagent well",
        )
    base = payload.operation_key
    if len(base) > 422:
        raise HTTPException(
            400, "Use at most 422 characters for the bench execution key"
        )
    with service_for(user, service_class=BenchService) as service:
        service.bench_actor_id = user.user_id
        service.bench_plan_actor = is_plan_service(user)
        row = service.item(payload.item_euid)
        if row["state"] == "completed":
            # The final receipt recorded the exact originating pick, so retries may return it safely.
            done = service.operation_receipt(base)
            if done["command"]["request"].get("physical_pick") != request:
                raise HTTPException(409, "This item was completed by a different pick")
            return {**done["result"], "replayed": True}
        target = service.transfer_target(payload.item_euid, request)
        source_index_well = payload.reagent_well_euid
        if payload.stock_plate is not None:
            from bloom_lims.domain.index_stock import locate_stock, stock_well

            plate, mapping = locate_stock(service, request["stock_plate"])
            if (
                target["stage"] != "library_prep"
                or mapping["platform"] != target["platform"]
            ):
                raise HTTPException(
                    400,
                    "This stock plate must match the platform of the library being prepared",
                )
            well = stock_well(service, plate, payload.stock_well)
            source_index_well = well.euid
            reagent = service._content(well)
            from bloom_lims.domain.labware import properties
            from bloom_lims.domain.library_pool import stock_definition

            stock_definition(
                service, plate, well, properties(reagent).get("sequencing_index")
            )
    suffix = ":material"
    record_props = {}
    if target["operational_use"] is not None:
        record_props["operational_use"] = target["operational_use"]

    def transfer(key, kind, source, destination, template, props):
        return action(
            "transfer",
            TransferRequest(
                operation_key=key,
                operation=payload.operation + " " + kind,
                workset_euid=payload.workset_euid,
                source_holder_euids=[source],
                destination_holder_euid=destination,
                material_template_code=template,
                name=target["work_key"] + " " + kind,
                kind=kind,
                properties=props,
                bench_item_euid=payload.item_euid,
                bench_claim_euid=payload.claim_euid,
                consumed_quantity=(
                    payload.consumed_quantity if kind == "library" else None
                ),
            ),
            user,
        )

    inputs = target["holder_euid"]
    eluate_key = None
    if target["stage"] == "extraction":
        eluate_key = base + ":eluate"
        transfer(
            eluate_key,
            "transfer",
            inputs,
            payload.eluate_holder_euid,
            "material/sample/gdna/2.1",
            record_props,
        )
        inputs = payload.eluate_holder_euid
        kind = "extraction"
        template = "material/sample/gdna/2.1"
        record_props = {**record_props, "transfer_qc_assay": "dna_quant"}
    else:
        kind = "library"
        template = "material/library/" + target["platform"].lower() + "/2.1"
    transfer(
        base + suffix,
        kind,
        inputs,
        payload.destination_holder_euid,
        template,
        record_props,
    )
    if source_index_well:
        action(
            "associate_index",
            IndexRequest(
                operation_key=base + ":index",
                operation=payload.operation + " assign index",
                workset_euid=payload.workset_euid,
                library_well_euid=payload.destination_holder_euid,
                reagent_well_euid=source_index_well,
            ),
            user,
        )
    # Keep the exact pick under the native immutable completion command for safe resumption.
    data = {
        "item_euid": payload.item_euid,
        "bench_operation_key": base + suffix,
        "eluate_operation_key": eluate_key,
        "physical_pick": request,
    }
    with service_for(user, operation_key=base, service_class=BenchService) as service:
        service.bench_actor_id = user.user_id
        service.bench_plan_actor = is_plan_service(user)
        return service.execute(
            "complete_bench",
            data,
            operation_key=base,
            operation=payload.operation,
            workset_euid=payload.workset_euid,
        )


def integration_only(user, *, allow_verification=False):
    if is_plan_service(user):
        return
    if allow_verification and is_bench_service(
        user, "BLOOM_BENCH_VERIFICATION_PRINCIPAL_EUID"
    ):
        return
    raise HTTPException(
        403, "This operation requires its configured Atlas integration principal"
    )


@writes.post("/held-portions")
def held_portion(payload: HeldPortion, user: APIUser = Depends(require_write)):
    """Record an Atlas-signed reserve. This does not create work or select a pick."""
    integration_only(user, allow_verification=True)
    return perform("held_portion", payload, user)


@writes.post("/verified-picks")
def verified_pick(payload: VerifiedPick, user: APIUser = Depends(require_write)):
    integration_only(user, allow_verification=True)
    return perform("verified_pick", payload, user)


@reads.get("/verified-picks")
def verified_pick_by_source(
    atlas_test_tenant_id: UUID,
    atlas_test_euid: str,
    source_material_euid: str,
    stage: Literal["extraction", "quant"],
    user: APIUser = Depends(require_read),
):
    integration_only(user, allow_verification=True)
    with service_for(user, service_class=BenchService) as service:
        return service.verified_pick_by_identity(
            atlas_test_tenant_id=atlas_test_tenant_id,
            atlas_test_euid=atlas_test_euid,
            source_material_euid=source_material_euid,
            stage=stage,
        )


@writes.post("/run-chronology")
def run_chronology(payload: RunChronology, user: APIUser = Depends(owy_registrar)):
    """Bind a source timestamp and evidence to an actual OWY observation."""
    return perform("record_run_chronology", payload, user)


@writes.post("/library-viability")
def library_viability(
    payload: LibraryViability, user: APIUser = Depends(require_write)
):
    """Record an operator assessment for one observed library membership."""
    if user.is_service_account:
        raise HTTPException(
            403, "A library assessment requires an authenticated operator"
        )
    return perform("record_library_viability", payload, user)


@reads.get("/recovery-evidence")
def recovery_evidence(
    atlas_test_tenant_id: UUID,
    atlas_test_euid: str = Query(min_length=1),
    source_material_euid: str = Query(min_length=1),
    platform: Platform = Query(),
    reserve_portion_euid: str | None = Query(default=None, min_length=1),
    user: APIUser = Depends(require_read),
):
    """Resolve evidence for exactly one signed contribution and one ordered platform."""
    integration_only(user)
    with service_for(user, service_class=BenchService) as service:
        return service.recovery_evidence(
            atlas_test_tenant_id=atlas_test_tenant_id,
            atlas_test_euid=atlas_test_euid,
            source_material_euid=source_material_euid,
            platform=platform,
            reserve_portion_euid=reserve_portion_euid,
        )


@writes.post("/extraction-starts")
def start_extraction(payload: BenchItemAction, user: APIUser = Depends(require_write)):
    return perform("request_extraction_start", payload, user)


@writes.post("/quant-starts")
def start_quant(payload: BenchItemAction, user: APIUser = Depends(require_write)):
    return perform("request_quant_start", payload, user)


@reads.get("/start-intents")
def start_intents(
    state: Literal["waiting", "requested", "adopted"],
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    user: APIUser = Depends(require_read),
):
    integration_only(user)
    with service_for(user, service_class=BenchService) as service:
        return service.start_intents(state, cursor, limit)


@reads.get("/start-intents/by-test")
def test_intent(
    atlas_test_tenant_id: UUID,
    atlas_test_euid: str = Query(min_length=1),
    user: APIUser = Depends(require_read),
):
    integration_only(user, allow_verification=True)
    with service_for(user, service_class=BenchService) as service:
        context = fulfillment.find(
            service, fulfillment.test_key(atlas_test_tenant_id, atlas_test_euid)
        )
        return {"intent": fulfillment.context_row(context) if context else None}


@writes.post("/plan-adoptions")
def adopt(payload: AdoptPlan, user: APIUser = Depends(require_write)):
    integration_only(user)
    return perform("adopt_plan", payload, user)


@writes.post("/withdrawals")
def withdraw(payload: CancelPick, user: APIUser = Depends(require_write)):
    return perform("withdraw_pick", payload, user)


@writes.post("/source-measurements")
def measure(payload: MeasurePortion, user: APIUser = Depends(require_write)):
    return perform("measure_portion", payload, user)


@writes.post("/source-selections")
def select_source(payload: ChooseSource, user: APIUser = Depends(require_write)):
    return perform("choose_fulfillment_source", payload, user)


@writes.post("/rework-requests")
def rework(payload: ReworkRequest, user: APIUser = Depends(require_write)):
    return perform("record_rework", payload, user)


@writes.post("/source-promotions")
def promote(payload: PromoteSource, user: APIUser = Depends(require_write)):
    return perform("promote_fulfillment_source", payload, user)


@reads.get("/storage-tubes/{euid}/location")
def storage_tube_location(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user, service_class=BenchService) as service:
        return service.storage_tube_location(euid)


@writes.post("/storage-racks")
def storage_rack(payload: StorageRack, user: APIUser = Depends(require_admin)):
    return perform("designate_storage_rack", payload, user)


@writes.post("/gdna-storage")
def store(payload: StorePortion, user: APIUser = Depends(require_write)):
    return perform("store_gdna", payload, user)


@writes.post("/gdna-retrievals")
def retrieve(payload: RetrievePortion, user: APIUser = Depends(require_write)):
    return perform("retrieve_gdna", payload, user)


@writes.post("/biospecimen-exits")
def exit_tube(payload: ExitTube, user: APIUser = Depends(require_write)):
    return perform("exit_biospecimen", payload, user)


@writes.post("/destruction-decisions")
def disposition_decision(
    payload: DestructionDecision, user: APIUser = Depends(require_admin)
):
    return perform("record_destruction_decision", payload, user)


router.include_router(reads)
router.include_router(writes)
