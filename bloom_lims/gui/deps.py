"""GUI authentication uses the same native tenant grants as the published APIs."""

from fastapi import HTTPException, Request

from bloom_lims.config import get_settings
from bloom_lims.gui.errors import AuthenticationRequiredException


def get_allowed_domains() -> list[str]:
    domains = get_settings().auth.cognito_allowed_domains
    if not domains:
        raise RuntimeError("Bloom allowed email domains must be explicitly configured")
    return domains


def require_auth(request: Request) -> dict:
    from bloom_lims.api.v1.dependencies import authenticate_session

    try:
        user = authenticate_session(request)
    except (ValueError, LookupError, PermissionError) as exc:
        raise HTTPException(403, str(exc)) from exc
    if user is None:
        raise AuthenticationRequiredException()
    return user.dict()
