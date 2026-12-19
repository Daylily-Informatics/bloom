"""Explicit Bloom admin operations. Possessing a service credential is insufficient."""

from typing import Literal
from uuid import UUID

from daylily_auth_cognito.errors import InvalidCredentials, Unavailable
from daylily_tapdb.revisions import RevisionConflict
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import DBAPIError

from bloom_lims.attribution import request_identity_id
from bloom_lims.auth.appointments import consume_approval, record_appointment

router = APIRouter(
    prefix="/admin/appointments", tags=["Bloom administrator appointments"]
)


class Appointment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: UUID
    operation_id: UUID


@router.post("/{action}")
def appoint(
    request: Request,
    action: Literal["designate_first_owner", "accept_first_owner", "appoint_admin"],
    body: Appointment,
    approval: str = Header(alias="X-DAYLILY-Delegation", min_length=1),
):
    """Use the exact action, tenant and operation ID authorized by the verified human in Login."""
    try:
        actor, receipt = consume_approval(
            approval,
            purpose=action,
            request_id=request_identity_id(),
            tenant_id=body.tenant_id,
            operation_id=body.operation_id,
        )
        request.state.actor = actor.actor_subject
        request.state.auth_mode = "login_appointment"
        result = record_appointment(actor, receipt)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except InvalidCredentials as exc:
        raise HTTPException(401, str(exc)) from exc
    except Unavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except DBAPIError as exc:
        if getattr(exc.orig, "pgcode", None) in {"40001", "40P01", "23505"}:
            raise HTTPException(
                409,
                "Concurrent appointment. Request fresh proof for the same operation ID.",
            ) from exc
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
