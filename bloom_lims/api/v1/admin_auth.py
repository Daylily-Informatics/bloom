"""Native tenant membership and credential administration through APIs."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from bloom_lims.api.v1.auth_context import authorization_for
from bloom_lims.api.v1.dependencies import APIUser, require_access_admin, require_admin
from bloom_lims.api.v1.user_api_tokens import TokenCreateRequest, TokenRevokeRequest
from bloom_lims.auth.kahlo import lookup

router = APIRouter(prefix="/admin", tags=["Admin Auth"])


class IdentityProvisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issuer: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    email: str = Field(min_length=1)
    name: str = Field(min_length=1)
    groups: list[str] = Field(min_length=1)


class GroupMemberAddRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1)


class MembershipRemoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)


class AdminIssueTokenRequest(TokenCreateRequest):
    user_id: str = Field(min_length=1)


@router.post("/identities")
def provision_identity(
    payload: IdentityProvisionRequest, user: APIUser = Depends(require_access_admin)
):
    with authorization_for(user) as (service, actor):
        result = service.provision_receipt(**payload.model_dump())
        service.session.commit()
        return result


@router.get("/graph-readers/kahlo")
def kahlo_graph_reader(user: APIUser = Depends(require_admin)):
    """Lookup only the registered Kahlo service in this administrator's tenant."""
    with authorization_for(user) as (service, _actor):
        return lookup(service)


@router.get("/groups")
def list_groups(user: APIUser = Depends(require_admin)):
    with authorization_for(user) as (service, actor):
        result = service.groups()
        return {"items": result, "total": len(result)}


@router.get("/groups/{group_code}/members")
def list_group_members(group_code: str, user: APIUser = Depends(require_admin)):
    with authorization_for(user) as (service, actor):
        result = service.members(group_code)
        return {"items": result, "total": len(result)}


@router.post("/groups/{group_code}/members")
def add_group_member(
    group_code: str,
    payload: GroupMemberAddRequest,
    user: APIUser = Depends(require_access_admin),
):
    with authorization_for(user) as (service, actor):
        result = service.add_membership(payload.user_id, group_code)
        service.session.commit()
        return result


@router.delete("/groups/{group_code}/members/{member_user_id}")
def remove_group_member(
    group_code: str,
    member_user_id: str,
    payload: MembershipRemoveRequest,
    user: APIUser = Depends(require_access_admin),
):
    with authorization_for(user) as (service, actor):
        result = service.remove_membership(
            member_user_id, group_code, expected_revision=payload.expected_revision
        )
        service.session.commit()
        return result


@router.get("/user-tokens")
def list_tokens(user: APIUser = Depends(require_admin)):
    with authorization_for(user) as (service, actor):
        result = service.credentials()
        return {"items": result, "total": len(result)}


@router.post("/user-tokens")
def issue_token(
    payload: AdminIssueTokenRequest, user: APIUser = Depends(require_access_admin)
):
    with authorization_for(user) as (service, actor):
        result = service.issue_token(
            owner_euid=payload.user_id,
            actor=actor,
            name=payload.token_name,
            scope=payload.scope,
            expires_in_days=payload.expires_in_days,
            note=payload.note,
        )
        service.session.commit()
        return result


@router.delete("/user-tokens/{token_id}")
def revoke_token(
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


@router.get("/user-tokens/{token_id}/usage")
def usage(token_id: str, user: APIUser = Depends(require_admin)):
    with authorization_for(user) as (service, actor):
        return {
            "items": service.credential_usage(token_id, actor=actor),
            "basis": "native_mutation_audit",
        }
