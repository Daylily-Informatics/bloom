"""Bloom's v4 identity cookie and one-use direct-login transactions."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from daylily_auth_cognito.browser import Cognito, Login, Transaction
from daylily_auth_cognito.errors import AccessDenied, InvalidCredentials, Unavailable
from daylily_auth_cognito.runtime import CognitoVerifier
from daylily_auth_cognito.sessions import Session, SignedCookieSessions
from daylily_auth_cognito.web import Browser
from fastapi import FastAPI, HTTPException, Request

from bloom_lims.auth.workforce import workforce_email
from bloom_lims.config import get_settings
from bloom_lims.gui.staff_session import BrokerCookies, StaffSession

COOKIE = "__Host-bloom-workforce-v4"
FIELDS = frozenset(
    {
        "tenant_id",
        "principal_euid",
        "verified_workforce_email",
        "name",
    }
)
BROKER_FIELDS = FIELDS | {"staff_session", "logout_generation"}


def public_origin() -> str:
    auth = get_settings().auth
    url = (
        auth.external_broker.callback_url
        if auth.mode == "external_broker"
        else auth.cognito_redirect_uri
    )
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError(
            "Bloom requires an explicit HTTPS callback with a registered hostname"
        )
    return f"https://{parsed.netloc}"


def _authorize(session: Session) -> bool:
    """Check credential binding here. Bloom resolves native rights on each request."""
    auth = get_settings().auth
    expected = (
        auth.external_broker.login_url
        if auth.mode == "external_broker"
        else f"https://cognito-idp.{auth.cognito_region}.amazonaws.com/{auth.cognito_user_pool_id}"
    )
    record = session.context
    try:
        return (
            session.identity.issuer == expected
            and set(record)
            == (BROKER_FIELDS if auth.mode == "external_broker" else FIELDS)
            and bool(UUID(record["tenant_id"]).int)
            and bool(record["principal_euid"])
            and workforce_email(record["verified_workforce_email"])
            == record["verified_workforce_email"]
        )
    except (PermissionError, ValueError, AttributeError, TypeError):
        return False


class LoginTransactions:
    """Transient PKCE state for direct Cognito, shared across local workers."""

    def __init__(self, path: Path):
        if not path.is_absolute():
            raise ValueError(
                "Direct Cognito requires an absolute auth.cognito_transaction_db"
            )
        self.path = path
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            if os.fstat(fd).st_mode & 0o077:
                raise ValueError(
                    "The login transaction database must be private to its owner"
                )
        finally:
            os.close(fd)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS pending (k TEXT PRIMARY KEY, payload TEXT NOT NULL, expires INTEGER NOT NULL)"
            )

    def put(self, key: str, transaction: Transaction) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM pending WHERE expires <= ?", (int(time.time()),))
            db.execute(
                "INSERT INTO pending VALUES (?, ?, ?)",
                (key, json.dumps(asdict(transaction)), transaction.expires_at),
            )

    def take(self, key: str) -> Transaction | None:
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute(
                "DELETE FROM pending WHERE k = ? RETURNING payload", (key,)
            ).fetchone()
        if not row:
            return None
        data = json.loads(row[0])
        for field in ("provider", "scopes"):
            data[field] = tuple(data[field])
        return Transaction(**data)


def cognito_verifier(auth) -> CognitoVerifier:
    return CognitoVerifier(
        region=auth.cognito_region,
        user_pool_id=auth.cognito_user_pool_id,
        client_id=auth.cognito_client_id,
    )


def setup_bloom_session_middleware(app: FastAPI) -> None:
    auth = get_settings().auth
    secret = os.environ.get("BLOOM_SESSION_SECRET", auth.jwt_secret)
    lifetime = auth.session_timeout_minutes * 60
    external = auth.mode == "external_broker"
    scope = f"bloom:{auth.mode}:{public_origin()}"
    if external:
        scope += ":" + auth.external_broker.service_id
    app.state.bloom_browser = Browser(
        sessions=SignedCookieSessions(
            lifetime=lifetime,
            absolute_lifetime=lifetime,
            signing_key=secret.encode(),
            scope=scope,
            context_fields=BROKER_FIELDS if external else FIELDS,
            authorize=_authorize,
        ),
        cookie=COOKIE,
    )
    if external:
        app.state.bloom_attempts = BrokerCookies(secret.encode(), auth.external_broker)

        @app.middleware("http")
        async def clear_ended_session(request: Request, call_next):
            # Mounted TapDB requests carry the child ASGI app, but authentication
            # remains owned by the Bloom host.
            request.state.bloom_browser = app.state.bloom_browser
            request.state.bloom_attempts = app.state.bloom_attempts
            response = await call_next(request)
            if getattr(request.state, "ended_bloom_session", False):
                app.state.bloom_browser.logout(request, response)
            return response
    else:
        from bloom_lims.gui.routes.auth import resolve_cognito_login

        app.state.bloom_login = Login(
            name="bloom",
            provider=Cognito(
                verifier=cognito_verifier(auth),
                domain=auth.cognito_domain,
                client_secret=auth.cognito_client_secret or None,
            ),
            callback_url=auth.cognito_redirect_uri,
            transactions=LoginTransactions(Path(auth.cognito_transaction_db)),
            lifetime=300,
            scopes=tuple(auth.cognito_scopes),
            resolve=resolve_cognito_login,
        )


def local_browser_session(request: Request) -> Session | None:
    """Local binding only. Callback continuity and sign-out grant no access."""
    try:
        if get_settings().auth.mode != "external_broker":
            return request.app.state.bloom_browser.current(request)
        session = request.state.bloom_browser.current(request)
        # Logout can finish while a callback is waiting on Login. Its delayed
        # Set-Cookie must not become a session in the new browser generation.
        if not request.state.bloom_attempts.same_generation(
            request, session.context["logout_generation"]
        ):
            return None
        return session
    except (InvalidCredentials, AccessDenied):
        return None


def load_workforce_session(request: Request) -> Session | None:
    """Check the registered child once per request, before native authorization."""
    if hasattr(request.state, "bloom_workforce_session"):
        return request.state.bloom_workforce_session
    session = local_browser_session(request)
    auth = get_settings().auth
    if auth.mode == "external_broker":
        if session is not None:
            try:
                child = StaffSession.bound(
                    session.context.get("staff_session"),
                    broker=auth.external_broker,
                    subject=session.identity.subject,
                )
                child.require_current(auth.external_broker)
            except InvalidCredentials:
                session = None
            except AccessDenied as exc:
                raise HTTPException(403, "Bloom staff access denied") from exc
            except Unavailable as exc:
                raise HTTPException(503, "Login session status unavailable") from exc
        if session is None and COOKIE in request.cookies:
            request.state.ended_bloom_session = True
    request.state.bloom_workforce_session = session
    return session


def load_bloom_user_data(request: Request) -> dict | None:
    from bloom_lims.api.v1.dependencies import authenticate_session

    try:
        user = authenticate_session(request)
    except (ValueError, LookupError, PermissionError):
        return None
    return user.dict() if user else None
