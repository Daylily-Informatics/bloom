"""Native, tenant-scoped API credential self service."""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from bloom_lims.api.v1.auth_context import authorization_for
from bloom_lims.api.v1.dependencies import (
    APIUser,
    require_access_admin,
    require_api_auth,
)

router = APIRouter(prefix="/user-tokens", tags=["User API Tokens"])


class TokenCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token_name: str = Field(min_length=3, max_length=120)
    scope: Literal["internal_ro", "internal_rw", "admin"] = "internal_ro"
    expires_in_days: int = Field(default=2, ge=1, le=3650)
    note: str | None = None


class TokenRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    reason: str = Field(min_length=1)


@router.get("")
def list_user_tokens(user: APIUser = Depends(require_api_auth)):
    with authorization_for(user) as (service, actor):
        rows = service.credentials(owner_euid=actor.principal_euid)
        return {"items": rows, "total": len(rows)}


@router.post("")
def create_user_token(
    payload: TokenCreateRequest, user: APIUser = Depends(require_access_admin)
):
    with authorization_for(user) as (service, actor):
        result = service.issue_token(
            owner_euid=actor.principal_euid,
            actor=actor,
            name=payload.token_name,
            scope=payload.scope,
            expires_in_days=payload.expires_in_days,
            note=payload.note,
        )
        service.session.commit()
        return result


@router.delete("/{token_id}")
def revoke_user_token(
    token_id: str,
    payload: TokenRevokeRequest,
    user: APIUser = Depends(require_access_admin),
):
    with authorization_for(user) as (service, actor):
        result = service.revoke_token(
            token_id,
            actor=actor,
            expected_revision=payload.expected_revision,
            reason=payload.reason,
        )
        service.session.commit()
        return {"token": result}


@router.get("/{token_id}/usage")
def token_usage(
    token_id: str,
    limit: int = Query(100, ge=1, le=1000),
    user: APIUser = Depends(require_api_auth),
):
    with authorization_for(user) as (service, actor):
        result = service.credential_usage(token_id, actor=actor, limit=limit)
        return {
            "items": result,
            "total": len(result),
            "basis": "native_mutation_audit",
            "description": "Native mutations attributed to this credential. Read requests do not create duplicate usage objects.",
        }
