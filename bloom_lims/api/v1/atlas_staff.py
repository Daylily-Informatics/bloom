"""Atlas receiving reads authorized by native Bloom access and a staff delegation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import httpx
from daylily_tapdb.security_context import Attribution
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError
from starlette.concurrency import run_in_threadpool

from bloom_lims.api.v1.dependencies import APIUser, require_external_atlas_api_enabled
from bloom_lims.attribution import request_identity_id
from bloom_lims.auth.rbac import Permission
from bloom_lims.auth.workforce import workforce_email
from bloom_lims.config import get_settings, get_tapdb_db_config
from bloom_lims.domain.labware import LabwareService
from bloom_lims.native_runtime import database_session

router = APIRouter(prefix="/atlas", tags=["Atlas accession staff"])


class StaffScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    custody_tenant_id: UUID
    all_customers: StrictBool
    customer_tenant_ids: list[UUID]


@dataclass(frozen=True)
class StaffAuthorization:
    scope: StaffScope
    actor: Attribution
    email: str


async def staff_authorization(request, user, operation, resource, *, write_key=None):
    required = (
        Permission.BLOOM_WRITE if write_key is not None else Permission.BLOOM_READ
    )
    if not user.has_permission(required):
        raise HTTPException(
            403, "The native Atlas credential lacks the required Bloom permission"
        )
    credential = request.headers.get("X-DAYLILY-Delegation")
    if not credential:
        raise HTTPException(
            401, "Atlas must supply an operation-bound staff delegation"
        )
    auth = get_settings().auth
    broker = auth.external_broker
    if (
        auth.mode != "external_broker"
        or broker.service_id != "bloom"
        or not broker.service_token
        or not broker.handoff_exchange_url
    ):
        raise HTTPException(
            503, "Bloom's registered Login delegation configuration is required"
        )
    try:
        async with httpx.AsyncClient(
            verify=broker.ca_bundle or True, timeout=10
        ) as client:
            response = await client.post(
                broker.handoff_exchange_url,
                headers={
                    "Authorization": f"Bearer {broker.service_token}",
                    "X-DAYLILY-Service-ID": broker.service_id,
                },
                json={
                    "delegation": {
                        "action": "introspect",
                        "credential": credential,
                        "operation": operation,
                        "resource": resource,
                    }
                },
            )
    except httpx.RequestError:
        raise HTTPException(
            503, "Login delegation introspection is unavailable"
        ) from None
    if response.status_code != 200:
        status = response.status_code if response.status_code in (401, 403) else 503
        raise HTTPException(status, "Login rejected the delegation or is unavailable")
    try:
        claims = response.json()
        human = claims["user"]
        scope = StaffScope.model_validate(claims["accession_staff_scope"])
        op_id, subject = claims["operation_id"], human["canonical_user_id"]
        email = workforce_email(human["email"])
        if (
            claims.get("calling_service") != "atlas"
            or claims.get("operation") != operation
            or claims.get("resource") != resource
            or human.get("email_verified") is not True
            or human.get("verification_state") != "verified"
            or "daylily:internal-user" not in human["groups"]
            or not subject
            or not email
            or not op_id
            or (write_key is not None and op_id != write_key)
            or scope.custody_tenant_id != user.tenant_id
        ):
            raise ValueError(
                "Delegation does not match the verified caller and operation"
            )
    except (TypeError, ValueError, KeyError, PermissionError, ValidationError):
        raise HTTPException(
            403, "A verified, currently entitled Atlas staff member is required"
        ) from None
    actor = Attribution(
        "human", broker.login_url, subject, "bloom", request_identity_id(), op_id
    )
    return StaffAuthorization(scope, actor, email)


def staff_read(staff, operation):
    config = get_tapdb_db_config()
    # The tube and material stay in Bloom's canonical DAYLILY tenant.
    tenant = staff.scope.custody_tenant_id
    try:
        with database_session(actor=staff.actor, tenant_id=tenant) as session:
            service = LabwareService(
                session,
                tenant_id=tenant,
                email=staff.email,
                domain_code=config["domain_code"],
                owner_repo_name=config["owner_repo_name"],
            )
            return operation(service)
    except LookupError:
        raise HTTPException(404, "The selected Bloom tube is unavailable") from None
    except PermissionError:
        raise HTTPException(403, "Bloom runtime does not admit this scope") from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/tubes")
async def atlas_tubes(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    after_created_at: datetime | None = None,
    after_euid: str | None = Query(None, min_length=1),
    user: APIUser = Depends(require_external_atlas_api_enabled),
):
    if (after_created_at is None) != (after_euid is None):
        raise HTTPException(
            422, "Supply both the creation time and EUID to continue a tube listing"
        )
    if after_created_at is not None and after_created_at.utcoffset() is None:
        raise HTTPException(422, "The tube creation time must include its timezone")
    staff = await staff_authorization(
        request, user, "bloom.atlas-tube.browse", "tube-list"
    )
    return await run_in_threadpool(
        staff_read,
        staff,
        lambda service: service.browse_tubes(
            limit=limit,
            after_created_at=after_created_at,
            after_euid=after_euid,
        ),
    )


@router.get("/tubes/{euid}")
async def atlas_tube(
    request: Request,
    euid: str,
    user: APIUser = Depends(require_external_atlas_api_enabled),
):
    staff = await staff_authorization(request, user, "bloom.atlas-tube.identity", euid)

    def identity(service):
        return {
            **service.tube_identity(euid),
            "custody_tenant_id": str(service.tenant_id),
            "placement": service.material_placement(euid),
        }

    return await run_in_threadpool(staff_read, staff, identity)
