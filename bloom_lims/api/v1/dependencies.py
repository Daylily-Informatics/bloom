"""Verified authentication plus native, tenant-scoped Bloom authorization."""

from __future__ import annotations

from uuid import UUID

from daylily_auth_cognito.errors import AccessDenied, InvalidCredentials, Unavailable
from daylily_tapdb.security_context import Attribution
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from bloom_lims.attribution import verified_actor, verified_token
from bloom_lims.auth.native import (
    TOKEN_PREFIX,
    ResolvedIdentity,
    native_authorization,
    resolve_verified_identity,
    token_tenant,
)
from bloom_lims.auth.rbac import (
    ENABLE_ATLAS_API_GROUP,
    ENABLE_URSA_API_GROUP,
    Permission,
    effective_permissions,
    normalize_roles,
)
from bloom_lims.auth.workforce import (
    require_access_admin_email,
    verified_workforce_email,
    workforce_email,
)
from bloom_lims.config import get_settings
from bloom_lims.gui.web_session import cognito_verifier, load_workforce_session
from bloom_lims.native_runtime import database_session


class APIUser:
    def __init__(
        self,
        *,
        email: str,
        tenant_id: UUID,
        user_id: str,
        actor_issuer: str,
        actor_subject: str,
        roles: list[str],
        groups: list[str],
        auth_source: str,
        is_service_account=False,
        token_scope=None,
        token_id=None,
    ):
        if (
            not isinstance(tenant_id, UUID)
            or tenant_id.int == 0
            or not user_id
            or not actor_issuer
            or not actor_subject
        ):
            raise ValueError(
                "Explicit verified tenant and native principal identity are required"
            )
        self.email, self.tenant_id, self.user_id = email, tenant_id, user_id
        self.actor_issuer, self.actor_subject = actor_issuer, actor_subject
        self.roles = normalize_roles(roles)
        if not self.roles:
            raise PermissionError("A persisted Bloom role is required")
        self.role, self.groups = self.roles[0], sorted(set(groups))
        self.permissions = sorted(effective_permissions(self.roles))
        self.auth_source, self.is_service_account = auth_source, is_service_account
        self.token_scope, self.token_id = token_scope, token_id

    @classmethod
    def from_identity(
        cls,
        value: ResolvedIdentity,
        *,
        auth_source,
        roles=None,
        token_scope=None,
        token_id=None,
    ):
        return cls(
            email=value.email,
            tenant_id=value.tenant_id,
            user_id=value.principal_euid,
            actor_issuer=value.actor_issuer,
            actor_subject=value.actor_subject,
            roles=value.roles if roles is None else roles,
            groups=value.groups,
            auth_source=auth_source,
            is_service_account=token_id is not None,
            token_scope=token_scope,
            token_id=token_id,
        )

    def has_permission(self, permission):
        return str(permission) in self.permissions

    @property
    def is_admin(self):
        return self.has_permission(Permission.BLOOM_ADMIN)

    @property
    def can_write(self):
        return self.has_permission(Permission.BLOOM_WRITE)

    @property
    def is_token_authenticated(self):
        return self.auth_source == "token"

    def dict(self):
        return {
            "email": self.email,
            "username": self.email,
            "tenant_id": str(self.tenant_id),
            "user_id": self.user_id,
            "principal_euid": self.user_id,
            "actor_issuer": self.actor_issuer,
            "actor_subject": self.actor_subject,
            "roles": self.roles,
            "role": self.role,
            "groups": self.groups,
            "permissions": self.permissions,
            "auth_source": self.auth_source,
            "is_service_account": self.is_service_account,
            "token_scope": self.token_scope,
            "token_id": self.token_id,
        }


def _tenant(value):
    if not value:
        raise PermissionError("Verified authentication omitted tenant_id")
    tenant = UUID(str(value))
    if tenant.int == 0:
        raise PermissionError("A zero tenant is not a provisioned Bloom tenant")
    return tenant


def authenticate_session(request):
    principal = load_workforce_session(request)
    if principal is None:
        return None
    context = principal.context
    tenant = _tenant(context.get("tenant_id"))
    issuer, subject = principal.identity.issuer, principal.identity.subject
    verified_actor(kind="human", issuer=issuer, subject=subject)
    resolved = resolve_verified_identity(
        issuer=issuer,
        subject=subject,
        tenant_id=tenant,
        email=context["verified_workforce_email"],
    )
    if context.get("principal_euid") != resolved.principal_euid:
        raise PermissionError(
            "Browser principal differs from current native membership"
        )
    return APIUser.from_identity(resolved, auth_source="session")


def _authenticate_bloom_token(request, token):
    from bloom_lims.gui.web_session import public_origin

    tenant = token_tenant(token)
    issuer = public_origin() + "/auth/api-token"
    # The lookup is attributed to the actual verifier service, not an unverified caller.
    from bloom_lims.attribution import request_identity_id

    request_id = request_identity_id()
    lookup_actor = Attribution(
        "service",
        issuer,
        "bloom-api-token-authenticator",
        "bloom",
        request_id,
        request_id,
    )
    with database_session(actor=lookup_actor, tenant_id=tenant) as session:
        owner, credential_euid, scope, roles = native_authorization(
            session, tenant_id=tenant
        ).validate_token(token)
    workforce_email(owner.email)
    verified_token(credential_euid)
    user = APIUser.from_identity(
        owner,
        auth_source="token",
        roles=roles,
        token_scope=scope,
        token_id=credential_euid,
    )
    user.actor_issuer = issuer
    user.actor_subject = credential_euid
    return user


def authenticate_request(
    request: Request, credentials: HTTPAuthorizationCredentials | None = None
) -> APIUser:
    if credentials is None and request.headers.get("Authorization"):
        from fastapi.security.utils import get_authorization_scheme_param

        scheme, value = get_authorization_scheme_param(request.headers["Authorization"])
        if scheme.lower() != "bearer" or not value:
            raise HTTPException(401, "Bearer authentication required")
        credentials = HTTPAuthorizationCredentials(scheme=scheme, credentials=value)
    try:
        if credentials is not None:
            token = credentials.credentials
            if token.startswith(TOKEN_PREFIX):
                user = _authenticate_bloom_token(request, token)
            else:
                auth = get_settings().auth
                access = cognito_verifier(auth).verify_access(
                    token, required_scopes=frozenset(auth.cognito_scopes)
                )
                claims = access.claims
                issuer, subject = access.issuer, access.subject
                tenant = _tenant(claims.get("custom:tenant_id"))
                verified_actor(kind="human", issuer=issuer, subject=subject)
                identity = resolve_verified_identity(
                    issuer=issuer,
                    subject=subject,
                    tenant_id=tenant,
                    email=verified_workforce_email(
                        claims.get("email"), claims.get("email_verified")
                    ),
                )
                user = APIUser.from_identity(identity, auth_source="cognito")
        else:
            user = authenticate_session(request)
            if user is None:
                raise HTTPException(
                    401,
                    "Authentication required",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        request.state.auth_mode, request.state.authorized_by_email = (
            user.auth_source,
            user.email,
        )
        request.state.tenant_id = user.tenant_id
        return user
    except HTTPException:
        raise
    except Unavailable as exc:
        raise HTTPException(503, "Identity service unavailable") from exc
    except (PermissionError, LookupError, AccessDenied) as exc:
        raise HTTPException(403, str(exc)) from exc
    except (ValueError, KeyError, InvalidCredentials) as exc:
        raise HTTPException(
            401,
            "Invalid explicit authentication identity",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


async def get_api_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(
        HTTPBearer(auto_error=False)
    ),
) -> APIUser:
    user = await run_in_threadpool(authenticate_request, request, credentials)
    verified_actor(
        kind="service" if user.is_token_authenticated else "human",
        issuer=user.actor_issuer,
        subject=user.actor_subject,
    )
    return user


async def require_api_auth(user: APIUser = Depends(get_api_user)):
    return user


async def require_read(user: APIUser = Depends(get_api_user)):
    if not user.has_permission(Permission.BLOOM_READ):
        raise HTTPException(403, "Read permission required")
    return user


async def require_write(user: APIUser = Depends(get_api_user)):
    if not user.has_permission(Permission.BLOOM_WRITE):
        raise HTTPException(403, "Write permission required")
    return user


async def require_admin(user: APIUser = Depends(get_api_user)):
    if not user.has_permission(Permission.BLOOM_ADMIN):
        raise HTTPException(403, "Admin permission required")
    return user


async def require_access_admin(user: APIUser = Depends(require_admin)):
    if user.auth_source not in {"session", "cognito"}:
        raise HTTPException(
            403, "A signed-in human administrator is required to manage Bloom access"
        )
    try:
        require_access_admin_email(user.email)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return user


async def require_external_token_auth(user: APIUser = Depends(get_api_user)):
    if not user.is_token_authenticated:
        raise HTTPException(
            401, "External endpoint requires a Bloom API bearer credential"
        )
    return user


def _require_group(user, group):
    if group not in user.groups:
        raise HTTPException(403, f"Native group membership required: {group}")
    return user


async def require_external_atlas_api_enabled(
    user: APIUser = Depends(require_external_token_auth),
):
    return _require_group(user, ENABLE_ATLAS_API_GROUP)


async def require_external_ursa_api_enabled(
    user: APIUser = Depends(require_external_token_auth),
):
    return _require_group(user, ENABLE_URSA_API_GROUP)


def require_permission(permission):
    async def check(user: APIUser = Depends(get_api_user)):
        if not user.has_permission(permission):
            raise HTTPException(403, f"Permission required: {permission}")
        return user

    return check


async def optional_api_auth(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(
        HTTPBearer(auto_error=False)
    ),
):
    if (
        credentials is None
        and not request.headers.get("Authorization")
        and await run_in_threadpool(load_workforce_session, request) is None
    ):
        return None
    return await get_api_user(request, credentials)
