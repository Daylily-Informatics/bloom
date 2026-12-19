from __future__ import annotations

import logging
from contextlib import contextmanager
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from bloom_lims.anomalies import AnomalyRecord, TapdbAnomalyRepository
from bloom_lims.api.v1.dependencies import APIUser, get_api_user, require_api_auth
from bloom_lims.attribution import current_attribution
from bloom_lims.health import check_database_health
from bloom_lims.native_runtime import database_session
from bloom_lims.observability import (
    build_anomaly_frame,
    build_api_health_payload,
    build_auth_health_payload,
    build_db_health_payload,
    build_endpoint_health_payload,
    build_my_health_payload,
    build_obs_services_payload,
)

router = APIRouter(tags=["Health"])
logger = logging.getLogger(__name__)


def _record_auth(request: Request, user: APIUser) -> None:
    request.app.state.observability.record_auth_event(
        status="ok",
        mode=user.auth_source,
        detail=request.url.path,
        service_principal=user.auth_source == "token",
        principal_email=getattr(user, "email", "") or "",
    )


@contextmanager
def _anomaly_repository(user: APIUser):
    with database_session(
        actor=current_attribution(), tenant_id=user.tenant_id
    ) as session:
        yield TapdbAnomalyRepository(session)


@router.get("/obs_services")
async def obs_services(
    request: Request,
    user: Annotated[APIUser, Depends(require_api_auth)],
) -> dict:
    _record_auth(request, user)
    projection, snapshot = request.app.state.observability.obs_services_snapshot()
    return build_obs_services_payload(request, projection=projection, snapshot=snapshot)


@router.get("/obs_documentation")
async def obs_documentation(
    request: Request,
    user: Annotated[APIUser, Depends(require_api_auth)],
) -> dict:
    """Return selected release text without exposing records or credentials."""
    from bloom_lims import __version__
    from bloom_lims.observability import DOCUMENTATION_CONTRACT, SERVICE_NAME

    _record_auth(request, user)
    return {
        "service": SERVICE_NAME,
        "version": __version__,
        "contract_version": DOCUMENTATION_CONTRACT,
        "documents": [
            {
                "id": "follow-a-container",
                "title": "Follow a container in Bloom",
                "summary": "Distinguish a container from its contents and its location.",
                "body": (
                    "Open the container by its identifier. Inspect its current placement and follow "
                    "the material links to the associated receipts. A position such as A01 is local "
                    "to its plate. Changing a tube to a disposal status ends its current placement "
                    "and preserves its history."
                ),
            },
            {
                "id": "read-run-lineage",
                "title": "Read run and transfer history",
                "summary": "Follow a run to the registered revisions of its data.",
                "body": (
                    "Select the run in Bloom. Follow its references to the source revisions in "
                    "Dewey. An OWY attempt can fail without producing transferred data. Direct "
                    "arrival can have no transfer. Each copy represents the same output."
                ),
            },
        ],
        "glossary": [
            {
                "id": "placement",
                "term": "Placement",
                "definition": "The location a container occupies for a recorded interval.",
            },
            {
                "id": "portion",
                "term": "Portion",
                "definition": "An identified quantity of material whose history follows its source.",
            },
            {
                "id": "transfer-attempt",
                "term": "Transfer attempt",
                "definition": "One attempt by OWY to move registered data, including any resumed work.",
            },
        ],
    }


@router.get("/api_health")
async def api_health(
    request: Request,
    user: Annotated[APIUser, Depends(require_api_auth)],
) -> dict:
    _record_auth(request, user)
    projection, families = request.app.state.observability.api_health()
    return build_api_health_payload(request, projection=projection, families=families)


@router.get("/endpoint_health")
async def endpoint_health(
    request: Request,
    user: Annotated[APIUser, Depends(require_api_auth)],
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=200),
) -> dict:
    _record_auth(request, user)
    projection, payload = request.app.state.observability.endpoint_health(
        offset=offset, limit=limit
    )
    return build_endpoint_health_payload(
        request,
        projection=projection,
        total=int(payload["total"]),
        offset=int(payload["offset"]),
        limit=int(payload["limit"]),
        items=list(payload["items"]),
    )


@router.get("/db_health")
async def db_health(
    request: Request,
    user: Annotated[APIUser, Depends(require_api_auth)],
) -> dict:
    _record_auth(request, user)
    started = monotonic()
    db_component = await check_database_health()
    details = db_component.details if isinstance(db_component.details, dict) else {}
    request.app.state.observability.record_db_probe(
        status="ok" if db_component.status == "healthy" else "error",
        latency_ms=float(db_component.latency_ms or ((monotonic() - started) * 1000)),
        detail=str(db_component.message or ""),
    )
    projection, payload = request.app.state.observability.db_health()
    if not payload.get("observed_at"):
        payload["observed_at"] = details.get("observed_at")
    return build_db_health_payload(request, projection=projection, db_health=payload)


def _anomaly_item(record: AnomalyRecord, *, environment: str) -> dict:
    # The native query already selects this deployment issuer, domain and tenant.
    # A historical row can carry the runtime mode in its old environment field.
    return {
        **record.__dict__,
        "recorded_environment": record.environment,
        "environment": environment,
    }


@router.get("/api/anomalies")
def list_anomalies(
    request: Request,
    user: Annotated[APIUser, Depends(require_api_auth)],
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
) -> dict:
    _record_auth(request, user)
    with _anomaly_repository(user) as repository:
        page = repository.list(skip=offset, limit=limit + 1)
    frame = build_anomaly_frame(request)
    has_more = len(page) > limit
    items = [
        _anomaly_item(record, environment=frame["environment"])
        for record in page[:limit]
    ]
    return {
        **frame,
        "items": items,
        "count": len(items),
        "has_more": has_more,
        "partial": offset != 0 or has_more,
    }


@router.get("/api/anomalies/{anomaly_id}")
def get_anomaly(
    anomaly_id: str,
    request: Request,
    user: Annotated[APIUser, Depends(require_api_auth)],
) -> dict:
    _record_auth(request, user)
    with _anomaly_repository(user) as repository:
        record = repository.get(anomaly_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Anomaly not found")
    frame = build_anomaly_frame(request)
    return {**frame, "item": _anomaly_item(record, environment=frame["environment"])}


@router.get("/my_health")
async def my_health(
    request: Request,
    user: Annotated[APIUser, Depends(get_api_user)],
) -> dict:
    if user.auth_source == "token":
        raise HTTPException(status_code=401, detail="Not authenticated")
    _record_auth(request, user)
    return build_my_health_payload(request, user)


@router.get("/auth_health")
async def auth_health(
    request: Request,
    user: Annotated[APIUser, Depends(require_api_auth)],
) -> dict:
    _record_auth(request, user)
    projection, payload = request.app.state.observability.auth_health()
    return build_auth_health_payload(
        request, projection=projection, auth_rollup=payload
    )
