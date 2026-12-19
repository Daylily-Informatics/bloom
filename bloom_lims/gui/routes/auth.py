from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import quote, urlencode, urljoin

from daylily_auth_cognito.errors import AccessDenied, InvalidCredentials, Unavailable
from daylily_auth_cognito.sessions import SessionProfile, Subject
from fastapi import APIRouter, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from bloom_lims import __version__
from bloom_lims.auth.workforce import verified_workforce_email
from bloom_lims.config import get_settings
from bloom_lims.gui.jinja import templates
from bloom_lims.gui.staff_session import (
    COOKIE_FLAGS,
    GENERATION,
    PRIVATE,
    RETRY,
    StaffSession,
    StaffSessionEnded,
    exchange,
)
from bloom_lims.gui.web_session import (
    load_bloom_user_data,
    local_browser_session,
    public_origin,
)

router = APIRouter()

_AUTH_ERROR_MESSAGES: dict[str, str] = {
    "authentication_failed": "Bloom could not complete authentication. Start sign-in again.",
    "invalid_state": "Bloom could not verify the sign-in session. Start sign-in again.",
    "missing_code": "Bloom did not receive an authorization code from Cognito. Start sign-in again.",
    "missing_tokens": "Bloom did not receive the tokens required to complete sign-in.",
    "token_exchange_failed": "Bloom could not exchange the Cognito authorization code for tokens. Start sign-in again.",
    "invalid_cognito_token": "Bloom received an invalid Cognito token. Start sign-in again.",
    "missing_email": "Bloom could not determine the email address for this sign-in.",
    "email_domain_auth_disabled": "Bloom sign-in is disabled for this deployment's allowed email domains.",
    "email_domain_not_allowed": "Your email domain is not allowed to access this Bloom deployment.",
    "session_bootstrap_failed": "Bloom signed you in, but could not initialize your local access profile.",
    "cognito_sign_in_misconfigured": (
        "Bloom Cognito sign-in is misconfigured. The shared app client callback/logout URLs "
        "or redirect URI do not match this Bloom deployment."
    ),
    "cognito_logout_misconfigured": (
        "Bloom cleared your local session, but the shared Cognito logout contract is misconfigured. "
        "Update the shared app client redirect URLs for this Bloom deployment."
    ),
    "external_broker_misconfigured": (
        "Bloom external broker sign-in is misconfigured. Update the broker login, callback, "
        "handoff exchange, and logout URLs for this deployment."
    ),
    "auth_error": "Bloom could not complete external broker sign-in. Start sign-in again.",
    "not_authorized": "Your account is not authorized for this Bloom deployment.",
}


def _next_path(raw_value: str | None) -> str:
    from urllib.parse import unquote

    value = str(raw_value or "").strip()
    decoded = unquote(value)
    if (
        not value.startswith("/")
        or decoded.startswith("//")
        or chr(92) in decoded
        or any(ord(c) < 32 for c in decoded)
    ):
        return "/"
    return value


def _start_external_broker_login(
    request: Request,
    *,
    next_path: str,
) -> RedirectResponse:
    settings = get_settings()
    broker = settings.auth.external_broker
    if request.cookies.get(RETRY):
        return RedirectResponse("/auth/logout", status_code=303, headers=PRIVATE)
    state_token = secrets.token_urlsafe(32)
    target = _next_path(next_path)
    query = urlencode(
        {
            "service": broker.service_id,
            "next": target,
            "callback_url": broker.callback_url,
            "state": state_token,
        }
    )
    result = RedirectResponse(
        url=f"{broker.login_url.rstrip('/')}?{query}",
        status_code=303,
        headers=PRIVATE,
    )
    request.app.state.bloom_attempts.start(request, result, state_token, target)
    return result


@router.get("/login", include_in_schema=False)
def get_login_page(request: Request, next: str = "/"):
    user_data = load_bloom_user_data(request) or {}
    auth_error = request.query_params.get("reason") or request.query_params.get("error")
    next_path = _next_path(next)

    if user_data.get("email") or user_data.get("user_id") or user_data.get("sub"):
        return RedirectResponse(url=next_path, status_code=303)

    cognito_login_url = f"/auth/login?next={quote(next_path, safe='/')}"

    template = templates.get_template("modern/login.html")
    context = {
        "request": request,
        "udat": user_data,
        "cognito_login_url": cognito_login_url,
        "auth_primary_href": f"/auth/login?next={quote(next_path, safe='/')}",
        "auth_error": auth_error,
        "version": __version__,
    }
    return HTMLResponse(content=template.render(context))


@router.get("/auth/login", include_in_schema=False)
async def auth_login(request: Request, next: str = "/"):
    if get_settings().auth.mode == "external_broker":
        return _start_external_broker_login(request, next_path=next)
    return await run_in_threadpool(
        request.app.state.bloom_browser.start,
        request.app.state.bloom_login,
        return_path=_next_path(next),
    )


def _auth_error_redirect(reason: str, *, next_path: str = "/") -> RedirectResponse:
    safe_reason = (reason or "authentication_failed").strip()
    safe_next = _next_path(next_path)
    return RedirectResponse(
        url=f"/auth/error?reason={quote(safe_reason)}&next={quote(safe_next, safe='/')}",
        status_code=303,
        headers=PRIVATE,
    )


def _auth_error_message(reason: str | None) -> str:
    normalized = str(reason or "").strip()
    if not normalized:
        return _AUTH_ERROR_MESSAGES["authentication_failed"]
    mapped = _AUTH_ERROR_MESSAGES.get(normalized)
    if mapped:
        return mapped
    if " " in normalized:
        return normalized
    readable = normalized.replace("_", " ").strip()
    if not readable:
        return _AUTH_ERROR_MESSAGES["authentication_failed"]
    return readable[:1].upper() + readable[1:]


def _principal_for_verified_identity(
    *,
    issuer: str,
    subject: str,
    tenant_id: str,
    email: str,
    email_verified: bool,
    name: str,
    identity_groups,
) -> SessionProfile:
    from uuid import UUID

    from bloom_lims.attribution import verified_actor
    from bloom_lims.auth.native import resolve_verified_identity

    if not isinstance(identity_groups, (list, tuple)) or not all(
        isinstance(g, str) for g in identity_groups
    ):
        raise AccessDenied("Invalid identity groups")
    try:
        email = verified_workforce_email(email, email_verified)
        tenant = UUID(str(tenant_id))
        if not tenant.int:
            raise ValueError("Missing tenant")
        verified_actor(kind="human", issuer=issuer, subject=subject)
        identity = resolve_verified_identity(
            issuer=issuer, subject=subject, tenant_id=tenant, email=email
        )
    except (ValueError, TypeError, LookupError, PermissionError) as exc:
        raise AccessDenied("Verified Bloom membership required") from exc
    return SessionProfile(
        Subject(identity.actor_issuer, identity.actor_subject),
        context={
            "tenant_id": str(identity.tenant_id),
            "verified_workforce_email": email,
            "principal_euid": identity.principal_euid,
            "name": name,
        },
    )


def resolve_cognito_login(login) -> SessionProfile:
    identity = login.identity
    claims = identity.claims
    return _principal_for_verified_identity(
        issuer=identity.issuer,
        subject=identity.subject,
        tenant_id=claims.get("custom:tenant_id"),
        email=claims.get("email"),
        email_verified=claims.get("email_verified"),
        name=str(claims.get("name") or claims.get("email")),
        identity_groups=claims.get("cognito:groups", ()),
    )


def _build_bloom_principal_from_external_broker(user: dict[str, Any]) -> SessionProfile:
    return _principal_for_verified_identity(
        issuer=get_settings().auth.external_broker.login_url,
        subject=user["canonical_user_id"],
        tenant_id=user["tenant_id"],
        email=user["email"],
        email_verified=user.get("email_verified"),
        name=str(user.get("display_name") or user["email"]),
        identity_groups=user.get("groups", []),
    )


async def _exchange_external_broker_handoff(code: str) -> dict[str, Any]:
    broker = get_settings().auth.external_broker
    return await run_in_threadpool(exchange, broker, {"code": code})


@router.get("/oauth_callback")
@router.get("/auth/callback")
def oauth_callback_get(request: Request):
    if get_settings().auth.mode != "cognito":
        raise HTTPException(404)
    try:
        return request.app.state.bloom_browser.finish(
            request, request.app.state.bloom_login
        )
    except AccessDenied:
        return _auth_error_redirect("not_authorized")
    except InvalidCredentials:
        if not request.query_params.get("code"):
            return _auth_error_redirect("missing_code")
        return _auth_error_redirect("invalid_cognito_token")
    except Unavailable:
        raise HTTPException(503, "Sign-in unavailable") from None


@router.get("/auth/daylily/callback", include_in_schema=False)
async def external_broker_callback_get(request: Request):
    broker = get_settings().auth.external_broker
    if get_settings().auth.mode != "external_broker":
        raise HTTPException(404)
    if str(request.url).partition("?")[0] != broker.callback_url.partition("?")[0]:
        return _auth_error_redirect("invalid_state")
    pending = request.app.state.bloom_attempts.lookup(request)
    if pending is None:
        return _auth_error_redirect("invalid_state")
    name, target = pending
    codes = request.query_params.getlist("code")
    if len(codes) != 1 or not codes[0]:
        response = _auth_error_redirect("missing_code")
        response.delete_cookie(name, **COOKIE_FLAGS)
        return response
    try:
        payload = await _exchange_external_broker_handoff(codes[0])
        if (
            payload.get("service") != broker.service_id
            or not isinstance(payload.get("user"), dict)
            or any(
                payload.get(key) is not None
                for key in ("access_purpose", "recipient_identity", "buyer_identity")
            )
        ):
            raise AccessDenied("Expected a registered staff handoff")
        child = StaffSession.bound(
            payload.get("staff_session"),
            broker=broker,
            subject=payload["user"]["canonical_user_id"],
        )
        current = local_browser_session(request)
        if current is not None and (
            current.identity.subject != child.subject
            or current.context["tenant_id"] != payload["user"]["tenant_id"]
        ):
            raise AccessDenied("Sign out before changing accounts or tenants")
        profile = await run_in_threadpool(
            _build_bloom_principal_from_external_broker, payload["user"]
        )
        response = RedirectResponse(
            _next_path(target), status_code=303, headers=PRIVATE
        )
        request.app.state.bloom_browser.establish(
            request,
            response,
            profile.subject,
            context={
                **profile.context,
                "staff_session": child.model_dump(),
                "logout_generation": request.cookies.get(GENERATION, ""),
            },
            valid_until=child.expires_at,
        )
    except AccessDenied:
        response = _auth_error_redirect("not_authorized")
    except (ValueError, KeyError, InvalidCredentials):
        response = _auth_error_redirect("auth_error")
    except Unavailable:
        response = JSONResponse(
            {"detail": "Broker sign-in unavailable"}, status_code=503, headers=PRIVATE
        )
    response.delete_cookie(name, **COOKIE_FLAGS)
    return response


@router.get("/auth/error", include_in_schema=False)
def auth_error(
    request: Request, reason: str = "authentication_failed", next: str = "/"
):
    next_path = _next_path(next)
    template = templates.get_template("modern/login.html")
    context = {
        "request": request,
        "udat": {},
        "cognito_login_url": f"/auth/login?next={quote(next_path, safe='/')}",
        "auth_primary_href": f"/auth/login?next={quote(next_path, safe='/')}",
        "auth_error": _auth_error_message(reason),
        "version": __version__,
    }
    return HTMLResponse(content=template.render(context), status_code=403)


@router.post("/login", include_in_schema=False)
async def login(_: Request, __: Response, email: str = Form(None)):
    if not email:
        return JSONResponse(
            content={
                "message": "Direct login is disabled. Please authenticate with Cognito SSO."
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    return JSONResponse(
        content={
            "message": "Direct login is disabled. Please authenticate with Cognito SSO."
        },
        status_code=status.HTTP_400_BAD_REQUEST,
    )


def _logout_page(request: Request, *, complete=False, status_code=200):
    auth = get_settings().auth
    retry = bool(request.cookies.get(RETRY)) or status_code != 200
    title = "Signed out of Bloom" if complete else "Sign out of Bloom?"
    if retry:
        title = "Sign-out incomplete"
    return HTMLResponse(
        templates.get_template("modern/login.html").render(
            request=request,
            udat={},
            version=__version__,
            logout_title=title,
            logout_complete=complete,
            logout_retry=retry,
            account_preferences_url=(
                urljoin(auth.external_broker.login_url, "/account/preferences")
                if auth.mode == "external_broker"
                else None
            ),
        ),
        status_code=status_code,
        # A no-referrer form submits Origin: null. Keep the exact POST origin check.
        headers={**PRIVATE, "Referrer-Policy": "same-origin"},
    )


@router.get("/signed-out", include_in_schema=False)
async def signed_out(request: Request):
    if get_settings().auth.mode != "external_broker":
        raise HTTPException(404)
    if request.cookies.get(RETRY):
        return _logout_page(request)
    if local_browser_session(request) is not None:
        return RedirectResponse("/", status_code=303, headers=PRIVATE)
    return _logout_page(request, complete=True)


def _direct_logout(request: Request):
    auth = get_settings().auth
    url = request.app.state.bloom_login.provider.logout_url(
        logout_uri=auth.cognito_logout_redirect_uri
    )
    result = RedirectResponse(url, status_code=303)
    request.app.state.bloom_browser.logout(request, result)
    return result


@router.get("/auth/logout", include_in_schema=False)
async def auth_logout_get(request: Request):
    if get_settings().auth.mode == "cognito":
        return _direct_logout(request)
    return _logout_page(request)


@router.post("/auth/logout", include_in_schema=False)
async def auth_logout_post(request: Request):
    auth = get_settings().auth
    if auth.mode == "cognito":
        return _direct_logout(request)
    if request.headers.get("origin") != public_origin():
        raise HTTPException(403, "Use the sign-out form on Bloom")
    result = RedirectResponse("/signed-out", status_code=303, headers=PRIVATE)
    broker = auth.external_broker
    attempts = request.app.state.bloom_attempts
    session = local_browser_session(request)
    child = None
    try:
        if session is not None:
            child = StaffSession.bound(
                session.context["staff_session"],
                broker=broker,
                subject=session.identity.subject,
            )
        elif request.cookies.get(RETRY):
            child = attempts.pending_child(request, broker)
    except StaffSessionEnded:
        child = None
    except (AccessDenied, InvalidCredentials) as exc:
        raise HTTPException(403, "Invalid sign-out binding") from exc
    retry = None
    if child is not None:
        try:
            await run_in_threadpool(child.revoke, broker)
        except (AccessDenied, Unavailable) as exc:
            retry = child
            result = _logout_page(
                request, status_code=403 if isinstance(exc, AccessDenied) else 503
            )
    attempts.logout(request, result, retry=retry)
    request.app.state.bloom_browser.logout(request, result)
    return result


@router.get("/logout")
async def logout():
    return RedirectResponse(url="/auth/logout", status_code=status.HTTP_303_SEE_OTHER)
