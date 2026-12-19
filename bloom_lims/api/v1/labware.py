"""API-first Bloom labware mutations and scoped reads for both viewers."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from typing import Literal
from uuid import UUID

from daylily_tapdb.models.template import generic_template
from daylily_tapdb.revisions import RevisionConflict
from daylily_tapdb.services.object_operations import object_payload
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import AwareDatetime, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from bloom_lims.api.v1.dependencies import (
    APIUser,
    require_external_atlas_api_enabled,
    require_read,
    require_write,
)
from bloom_lims.attribution import current_attribution
from bloom_lims.auth.rbac import Permission
from bloom_lims.config import get_tapdb_db_config
from bloom_lims.domain.historical_material import HistoricalMaterialService
from bloom_lims.domain.labware import CONTRACT, LabwareService, properties
from bloom_lims.domain.labware_contributions import contribution_candidates
from bloom_lims.domain.labware_projection import LabwareProjection, manifest_delimited
from bloom_lims.domain.pool_reconciliation import PoolReconciliationService
from bloom_lims.domain.quant_table import preview_quant_csv
from bloom_lims.domain.receiving_plates import ReceivingPlateService
from bloom_lims.domain.receiving_tubes import ReceivingTubeService
from bloom_lims.domain.reference_replay import ReferenceReplayService
from bloom_lims.integrations.dewey_revisions import RevisionReaderUnavailable
from bloom_lims.native_runtime import database_session
from bloom_lims.schemas.labware import (
    ChangeTubeScanRequest,
    CollectionTubeRequest,
    HistoricalMaterialChainRequest,
    IdentifierReferenceRequest,
    IndexRequest,
    MaterialRequest,
    ObjectBatch,
    ObjectBatchPreview,
    ObjectRequest,
    OwnerSnapshotRequest,
    PlacementRequest,
    PoolScope,
    PropertiesRequest,
    QCRequest,
    QuantCSVPreview,
    QuantDecisionRequest,
    ReceivingPlateDisposition,
    ReceivingPlateQuantHandoff,
    ReceivingPlateRequest,
    ReceivingTubeDisposition,
    ReconcilePoolScope,
    RecordPoolScope,
    ReextractionResolutionRequest,
    ReferenceReplayRequest,
    ReferenceRequest,
    RunRequest,
    StoragePlacementRequest,
    TransferRequest,
    TubeQuantCSVPreview,
    TubeQuantDecisionRequest,
    WorksetMembersRequest,
)

router = APIRouter()
reads = APIRouter(prefix="/labware", tags=["Labware"])
writes = APIRouter(prefix="/lab-actions/labware", tags=["Labware Actions"])


@contextmanager
def service_for(
    user, *, operation_key=None, correction_reason=None, service_class=LabwareService
):
    actor = current_attribution()
    if actor is None:
        raise HTTPException(403, "A verified native attribution is required")
    tenant_id = UUID(str(user.tenant_id))
    if operation_key is not None:
        actor = replace(
            actor, operation_id=operation_key, correction_reason=correction_reason
        )
    config = get_tapdb_db_config()
    try:
        with database_session(actor=actor, tenant_id=tenant_id) as session:
            yield service_class(
                session,
                tenant_id=tenant_id,
                email=user.email,
                domain_code=config["domain_code"],
                owner_repo_name=config["owner_repo_name"],
            )
    except RevisionReaderUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in {"40001", "40P01"} or getattr(
            exc.orig, "pgcode", None
        ) in {"40001", "40P01"}:
            raise HTTPException(
                409,
                "Physical inventory changed concurrently. Refresh the item and retry its original operation.",
            ) from exc
        raise
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def action(method, payload, user, *, service_class=LabwareService):
    data = payload.model_dump(mode="json")
    if isinstance(payload, RunRequest) and payload.description is None:
        # Keep replay identity for previously submitted run requests.
        data.pop("description")
    if isinstance(payload, RunRequest) and not data["additional_loads"]:
        data.pop("additional_loads")
    if (
        isinstance(payload, TransferRequest)
        and payload.reextracts_failed_quant_euid is None
    ):
        data.pop("reextracts_failed_quant_euid")
    if isinstance(payload, TransferRequest) and payload.bench_item_euid is None:
        data.pop("bench_item_euid")
    if isinstance(payload, TransferRequest):
        for field in ("proposal_euid", "decision_receipt_euid"):
            if data.get(field) is None:
                data.pop(field)
    if isinstance(payload, RecordPoolScope):
        for field in ("proposal_euid", "decision_receipt_euid"):
            if data.get(field) is None:
                data.pop(field)
    operation_key, operation = data.pop("operation_key"), data.pop("operation")
    workset_euid = data.pop("workset_euid")
    correction_reason = data.get("correction_reason")
    if method == "workset_members":
        data["workset_euid"] = data.pop("target_workset_euid")
    with service_for(
        user,
        operation_key=operation_key,
        correction_reason=correction_reason,
        service_class=service_class,
    ) as service:
        service.bench_actor_id = user.user_id
        return service.execute(
            method,
            data,
            operation_key=operation_key,
            operation=operation,
            workset_euid=workset_euid,
        )


@writes.post("/objects")
def create_object(payload: ObjectRequest, user: APIUser = Depends(require_write)):
    return action("create_object", payload, user)


def _batch_rows(payload, user, *, preview_service=None):
    """Use the existing command and receipt boundary for every row."""
    keys = Counter(
        row["operation_key"]
        for row in payload.rows
        if isinstance(row.get("operation_key"), str)
    )
    rows = []
    for number, fields in enumerate(payload.rows, 1):
        row = {"row": number}
        try:
            command = ObjectRequest.model_validate(fields)
            row["operation_key"] = command.operation_key
            if keys[command.operation_key] > 1:
                raise ValueError("Give every row a distinct operation key")
            if not command.name.strip() or command.template_code.split("/")[:2] not in (
                ["container", "plate"],
                ["container", "rack"],
                ["container", "tube"],
            ):
                raise ValueError(
                    "Choose a name and an empty tube, plate or rack template"
                )
            if preview_service is not None:
                row.update(
                    status="preview", preview=preview_service.preview_object(command)
                )
            else:
                result = create_object(command, user)
                row.update(
                    status="replayed" if result["replayed"] else "created",
                    object=result["object"],
                    operation_receipt_euid=result["operation_receipt_euid"],
                    operation_receipt_euid_spec_version=result[
                        "operation_receipt_euid_spec_version"
                    ],
                    positions=len(result.get("positions", [])),
                )
        except HTTPException as exc:
            if exc.status_code not in {400, 404, 409, 422}:
                raise
            row.update(status="rejected", detail=exc.detail, code=exc.status_code)
        except ValidationError as exc:
            row.update(
                status="rejected",
                code=422,
                detail=exc.errors(
                    include_input=False, include_url=False, include_context=False
                ),
            )
        except (LookupError, ValueError) as exc:
            if isinstance(exc, (IndexError, KeyError)):
                raise
            row.update(status="rejected", code=400, detail=str(exc))
        rows.append(row)
    return {"rows": rows}


def _preview_totals(payload, rows):
    """Calculate only supplied quantities and actual template positions on accepted rows."""
    quantity = payload.planned_quantity
    objects = positions = addresses = 0
    total = Decimal(0)
    for row in rows:
        if row["status"] != "preview":
            continue
        preview = row["preview"]
        n = len(preview["addresses"])
        if quantity and quantity.basis == "address" and not n:
            row.update(
                status="rejected",
                code=422,
                detail="Template has no addressed positions",
            )
            del row["preview"]
            continue
        objects += 1
        positions += preview["positions"]
        addresses += n
        if quantity:
            amount = Decimal(str(quantity.value)) * (
                n if quantity.basis == "address" else 1
            )
            total += amount
            preview["planned_total"] = {"value": str(amount), "unit": quantity.unit}
        if payload.label_copies is not None:
            preview["labels"] = payload.label_copies
    return {
        "objects": objects,
        "positions": positions,
        "addressed_positions": addresses,
        "planned_total": {"value": str(total), "unit": quantity.unit}
        if quantity
        else None,
        "labels": objects * payload.label_copies
        if payload.label_copies is not None
        else None,
    }


@reads.post("/objects/preview")
def preview_objects(payload: ObjectBatchPreview, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        result = _batch_rows(payload, user, preview_service=service)
        result["totals"] = _preview_totals(payload, result["rows"])
        return result


@writes.post("/objects/bulk")
def create_objects(payload: ObjectBatch, user: APIUser = Depends(require_write)):
    return _batch_rows(payload, user)


@writes.post("/receiving-plates")
def receive_plate(
    payload: ReceivingPlateRequest,
    user: APIUser = Depends(require_external_atlas_api_enabled),
):
    if not user.has_permission(Permission.BLOOM_WRITE):
        raise HTTPException(403, "The Atlas credential requires Bloom write permission")
    return action("receive_plate", payload, user, service_class=ReceivingPlateService)


@writes.post("/receiving-plate-quant-handoffs")
def receiving_quant(
    payload: ReceivingPlateQuantHandoff,
    user: APIUser = Depends(require_external_atlas_api_enabled),
):
    if not user.has_permission(Permission.BLOOM_WRITE):
        raise HTTPException(403, "The Atlas credential requires Bloom write permission")
    return action(
        "handoff_receiving_quant", payload, user, service_class=ReceivingPlateService
    )


@writes.post("/receiving-plate-dispositions")
def receiving_disposition(
    payload: ReceivingPlateDisposition,
    user: APIUser = Depends(require_external_atlas_api_enabled),
):
    if not user.has_permission(Permission.BLOOM_WRITE):
        raise HTTPException(403, "The Atlas credential requires Bloom write permission")
    return action(
        "dispose_receiving_plate", payload, user, service_class=ReceivingPlateService
    )


@reads.get("/tubes/{euid}/receiving-disposition")
def tube_receiving_disposition(
    euid: str, user: APIUser = Depends(require_external_atlas_api_enabled)
):
    """Read the current Bloom tube hold, referral status and physical receipt."""
    if not user.has_permission(Permission.BLOOM_READ):
        raise HTTPException(403, "The Atlas credential requires Bloom read permission")
    with service_for(user, service_class=ReceivingTubeService) as service:
        return service.receiving_disposition(euid)


@writes.post("/receiving-tube-dispositions")
def change_tube_receiving_disposition(
    payload: ReceivingTubeDisposition,
    user: APIUser = Depends(require_external_atlas_api_enabled),
):
    """Hold one tube, release its hold or request independent disposition review."""
    if not user.has_permission(Permission.BLOOM_WRITE):
        raise HTTPException(403, "The Atlas credential requires Bloom write permission")
    return action(
        "receiving_tube_disposition", payload, user, service_class=ReceivingTubeService
    )


@writes.post("/materials")
def create_material(payload: MaterialRequest, user: APIUser = Depends(require_write)):
    return action("create_material", payload, user)


@writes.post("/collection-tubes")
def create_collection_tube(
    payload: CollectionTubeRequest, user: APIUser = Depends(require_write)
):
    return action("create_collection_tube", payload, user)


@writes.post("/transfers")
def transfer(payload: TransferRequest, user: APIUser = Depends(require_write)):
    return action("transfer", payload, user)


@writes.post("/placements")
def place(payload: PlacementRequest, user: APIUser = Depends(require_write)):
    return action("place", payload, user)


@writes.post("/index-associations")
def associate_index(payload: IndexRequest, user: APIUser = Depends(require_write)):
    return action("associate_index", payload, user)


@writes.post("/storage-placements")
def store_container(
    payload: StoragePlacementRequest, user: APIUser = Depends(require_write)
):
    return action("store_container", payload, user)


@writes.post("/qc-results")
def attach_qc(payload: QCRequest, user: APIUser = Depends(require_write)):
    return action("attach_qc", payload, user)


@writes.post("/runs")
def register_run(payload: RunRequest, user: APIUser = Depends(require_write)):
    return action("register_run", payload, user)


@reads.post("/pools/pre-run-scope")
def pre_run_pool_scope(payload: PoolScope, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return LabwareProjection(service).pre_run_scope(payload.model_dump())


@writes.post("/pool-scopes")
def record_pool_scope(payload: RecordPoolScope, user: APIUser = Depends(require_write)):
    return action("record_pool_scope", payload, user)


@writes.post("/pool-scope-reconciliations")
def reconcile_pool_scope(
    payload: ReconcilePoolScope, user: APIUser = Depends(require_write)
):
    return action(
        "reconcile_pool_scope", payload, user, service_class=PoolReconciliationService
    )


@writes.post("/reference-replay-inputs")
def record_reference_replay_input(
    payload: ReferenceReplayRequest, user: APIUser = Depends(require_write)
):
    return action(
        "record_reference_replay_input",
        payload,
        user,
        service_class=ReferenceReplayService,
    )


@writes.post("/historical-material-chains")
def record_historical_material_chain(
    payload: HistoricalMaterialChainRequest, user: APIUser = Depends(require_write)
):
    return action(
        "record_historical_material_chain",
        payload,
        user,
        service_class=HistoricalMaterialService,
    )


@writes.post("/gdna-quant-decisions")
def record_quant_decision(
    payload: QuantDecisionRequest | TubeQuantDecisionRequest,
    user: APIUser = Depends(require_write),
):
    return action("record_quant_decision", payload, user)


@reads.post("/gdna-quant-csv/preview")
def quant_csv_preview(
    payload: QuantCSVPreview | TubeQuantCSVPreview,
    user: APIUser = Depends(require_read),
):
    with service_for(user) as service:
        return preview_quant_csv(service, payload.model_dump())


@reads.get("/tubes/{euid}/preservation")
def tube_preservation(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return service.tube_preservation(euid)


@writes.post("/reextraction-resolutions")
def resolve_source_preservation(
    payload: ReextractionResolutionRequest, user: APIUser = Depends(require_write)
):
    return action("resolve_source_preservation", payload, user)


@writes.post("/properties")
def edit_properties(payload: PropertiesRequest, user: APIUser = Depends(require_write)):
    return action("edit_properties", payload, user)


@writes.post("/workset-members")
def workset_members(
    payload: WorksetMembersRequest, user: APIUser = Depends(require_write)
):
    return action("workset_members", payload, user)


@writes.post("/tube-scans/change-link")
def change_tube_scan(
    payload: ChangeTubeScanRequest, user: APIUser = Depends(require_write)
):
    """Deactivate the exact Atlas scan assertion and optionally place it on another tube."""
    return action("change_tube_scan", payload, user)


@writes.post("/external-references")
def attach_reference(payload: ReferenceRequest, user: APIUser = Depends(require_write)):
    return action("attach_reference", payload, user)


@writes.post("/identifier-references")
def attach_identifier_reference(
    payload: IdentifierReferenceRequest, user: APIUser = Depends(require_write)
):
    return action("attach_identifier_reference", payload, user)


@reads.get("/catalog")
def catalog(user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        definitions = service.session.scalars(
            select(generic_template)
            .where(
                generic_template.domain_code == service.domain_code,
                generic_template.issuer_app_code == service.owner_repo_name,
                generic_template.json_addl["properties"]["labware_contract"].astext
                == CONTRACT,
                generic_template.is_deleted.is_(False),
            )
            .order_by(
                generic_template.category,
                generic_template.type,
                generic_template.subtype,
            )
        ).all()
        return {
            "templates": [
                object_payload(template, "template") for template in definitions
            ]
        }


@reads.get("/objects/{euid}")
def object_by_euid(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return service.object(euid)


@reads.get("/templates")
def template_by_coordinates(template_code: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return object_payload(service.template(template_code), "template")


@reads.get("/instances")
def instances_by_coordinates(template_code: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return {
            "objects": [
                object_payload(obj, "instance")
                for obj in service.instances(template_code)
            ]
        }


@reads.get("/positions/{parent_euid}")
def position(
    parent_euid: str,
    row: str | None = None,
    column: str | None = None,
    user: APIUser = Depends(require_read),
):
    with service_for(user) as service:
        obj = service.position_object(parent_euid, row=row, column=column)
        return {
            "object": object_payload(obj, "instance"),
            "position": properties(obj).get("position"),
        }


@reads.get("/occupants/{euid}")
def occupants(euid: str, request: Request, user: APIUser = Depends(require_read)):
    """Current occupants and their placement edges. See the graph for history."""
    # FastAPI would otherwise silently answer a historical request with today's data.
    if request.query_params:
        raise HTTPException(
            status_code=422,
            detail="Current occupancy accepts no query parameters. Use Labware DAG for relationship history.",
        )
    with service_for(user) as service:
        return {
            "holder_euid": euid,
            "occupants": service.occupants(euid),
        }


@reads.get("/contributions")
def contributions(
    start_euid: str = Query(..., min_length=1),
    focus_euid: str = Query(..., min_length=1),
    as_of: AwareDatetime | None = None,
    max_nodes: int = Query(2000, ge=1, le=10000),
    user: APIUser = Depends(require_read),
):
    """Prove at most one native tube and original portion for the selected well.

    This read returns physical relationships only. It confers no access to an
    Atlas request and takes no caller-supplied viewer or request assertion.
    """
    with service_for(user) as service:
        return contribution_candidates(
            service,
            start_euid=start_euid,
            focus_euid=focus_euid,
            as_of=as_of,
            max_nodes=max_nodes,
        )


@reads.get("/graph")
def graph(
    start_euid: str,
    request: Request,
    depth: int = Query(12, ge=0, le=12),
    max_nodes: int = Query(2000, ge=1, le=10000),
    parent_depth: int | None = Query(None, ge=0, le=12),
    focus_euid: str | None = Query(None, min_length=1),
    tube_euid: str | None = Query(None, min_length=1),
    biospecimen_euid: str | None = Query(None, min_length=1),
    material_focus_euid: str | None = Query(None, min_length=1),
    request_euid: str | None = None,
    as_of: AwareDatetime | None = None,
    user: APIUser = Depends(require_read),
):
    """Read a radius, or set both depths to follow separate native directions.

    A directional plate/rack includes physical context at zero depth. Select a
    permanent well/slot as focus to expand from that position alone. The replay
    cutoff applies to recorded relationships. Descriptive fields remain current.
    """
    if request_euid is not None:
        raise HTTPException(403, "Per-viewer request authorization is unavailable")
    if any(
        key is not None for key in (tube_euid, biospecimen_euid, material_focus_euid)
    ) and not (focus_euid and tube_euid and biospecimen_euid):
        raise HTTPException(
            422,
            "A contribution requires focus_euid, tube_euid and biospecimen_euid",
        )
    if (parent_depth is not None and "depth" not in request.query_params) or (
        parent_depth is None and (focus_euid is not None or as_of is not None)
    ):
        raise HTTPException(
            422, "Supply both parent_depth and depth for directional reads"
        )
    with service_for(user) as service:
        return LabwareProjection(service).graph(
            start_euid,
            depth,
            max_nodes,
            parent_depth=parent_depth,
            focus_euid=focus_euid,
            tube_euid=tube_euid,
            biospecimen_euid=biospecimen_euid,
            material_focus_euid=material_focus_euid,
            as_of=as_of,
        )


@reads.get("/operations/{operation_key:path}")
def operation_receipt(operation_key: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return service.operation_receipt(operation_key)


@reads.get("/tubes/{euid}/identity")
def tube_identity(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return service.tube_identity(euid)


@reads.get("/worksets/{euid}")
def workset(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return service.workset_roster(euid)


@reads.get("/material-placements/{euid}")
def material_placement(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return service.material_placement(euid)


@reads.get("/reference-sources")
def reference_sources(
    service_id: str,
    target_euid: str,
    target_tenant_id: UUID,
    external_euid_spec_version: str,
    object_kind: str,
    cursor: str | None = None,
    user: APIUser = Depends(require_read),
):
    with service_for(user) as service:
        return service.reference_sources(
            service_id=service_id,
            target_euid=target_euid,
            external_euid_spec_version=external_euid_spec_version,
            target_tenant_id=target_tenant_id,
            object_kind=object_kind,
            cursor=cursor,
        )


@reads.get("/materials/{euid}/provenance")
def material_provenance(euid: str, user: APIUser = Depends(require_read)):
    with service_for(user) as service:
        return service.material_provenance(euid)


@reads.post("/owner-snapshot")
def owner_snapshot(
    payload: OwnerSnapshotRequest, user: APIUser = Depends(require_read)
):
    with service_for(user) as service:
        return service.owner_snapshot(payload.model_dump())


@reads.get("/pools/{pool_euid}/manifest")
def pool_manifest(
    pool_euid: str,
    format: Literal["json", "csv", "tsv"] = "json",
    user: APIUser = Depends(require_read),
):
    with service_for(user) as service:
        result = LabwareProjection(service).manifest(pool_euid)
        if format == "json":
            return result
        return PlainTextResponse(
            manifest_delimited(result, "\t" if format == "tsv" else ","),
            media_type="text/tab-separated-values" if format == "tsv" else "text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="{pool_euid}-traceability.{format}"'
            },
        )


router.include_router(reads)
router.include_router(writes)
