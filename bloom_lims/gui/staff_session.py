"""Bloom's browser child of a staff session owned by DAYLILY Login."""

from __future__ import annotations

import hmac
import re
import secrets
from time import time

import httpx
from daylily_auth_cognito.errors import AccessDenied, InvalidCredentials, Unavailable
from fastapi import Request, Response
from itsdangerous import BadData, URLSafeSerializer, URLSafeTimedSerializer
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ATTEMPT_PREFIX = "__Host-bloom-attempt-"
GENERATION = "__Host-bloom-logout-generation"
RETRY = "__Host-bloom-logout-retry"
ATTEMPT_LIFETIME = 300
PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
COOKIE_FLAGS = {"secure": True, "httponly": True, "samesite": "lax", "path": "/"}


class StaffSessionEnded(InvalidCredentials):
    """A local binding expired or Login explicitly retired the session."""


class StaffSession(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    child_id: str = Field(min_length=1, max_length=128)
    subject: str = Field(min_length=1, max_length=512)
    service: str
    expires_at: int = Field(gt=0)

    @classmethod
    def bound(cls, value, *, broker, subject):
        try:
            child = cls.model_validate(value)
        except ValidationError as exc:
            raise InvalidCredentials("Invalid staff session") from exc
        if (
            child.service != broker.service_id
            or child.subject != subject
            or child.subject.strip() != child.subject
            or child.child_id.strip() != child.child_id
        ):
            raise AccessDenied("Staff session does not match this registration")
        if child.expires_at <= time():
            raise StaffSessionEnded("Staff session expired")
        return child

    def _operate(self, broker, action):
        return exchange(
            broker,
            {
                "session": {
                    "action": action,
                    "child_id": self.child_id,
                    "subject": self.subject,
                }
            },
        )

    def require_current(self, broker):
        result = self._operate(broker, "introspect")
        try:
            current = StaffSession.model_validate(result.get("staff_session"))
        except ValidationError as exc:
            raise Unavailable("Invalid Login session response") from exc
        if current != self:
            raise Unavailable("Login returned a different staff session")

    def revoke(self, broker):
        try:
            result = self._operate(broker, "revoke")
        except StaffSessionEnded:
            return
        if result.get("child_id") != self.child_id or result.get("status") != "revoked":
            raise Unavailable("Login did not confirm revocation")


def exchange(broker, body):
    """Only the configured registered service credential goes to Login."""
    try:
        response = httpx.post(
            broker.handoff_exchange_url,
            json=body,
            headers={
                "Authorization": f"Bearer {broker.service_token}",
                "X-DAYLILY-Service-ID": broker.service_id,
            },
            timeout=10.0,
            verify=broker.ca_bundle or True,
            follow_redirects=False,
        )
        if response.status_code == 400 and "code" in body:
            raise InvalidCredentials("Invalid broker handoff")
        payload = response.json()
    except (httpx.HTTPError, ValueError, OSError) as exc:
        raise Unavailable("Login service unavailable") from exc
    if not isinstance(payload, dict):
        raise Unavailable("Invalid Login response")
    if response.status_code == 401 and payload.get("detail") == "staff_session_ended":
        raise StaffSessionEnded("Staff session ended")
    if response.status_code == 403 and payload.get("detail") == "staff_access_denied":
        raise AccessDenied("Staff access denied")
    if response.status_code != 200:
        # A rejected service credential cannot establish that a person signed out.
        raise Unavailable("Login could not establish the session status")
    return payload


class BrokerCookies:
    """Independent, purpose-bound sign-in attempts and local sign-out retries."""

    def __init__(self, secret: bytes, broker):
        audience = f"{broker.service_id}:{broker.callback_url}".encode()
        self.key = hmac.digest(secret, b"bloom-staff-v1:" + audience, "sha256")
        self.retry = URLSafeTimedSerializer(self.key, salt="bloom-revoke")
        self.attempt = URLSafeTimedSerializer(self.key, salt="bloom-start")
        self.marker = URLSafeSerializer(self.key, salt="bloom-logout-generation")

    def _name(self, state: str):
        return ATTEMPT_PREFIX + hmac.digest(self.key, state.encode(), "sha256").hex()

    def same_generation(self, request: Request, bound: str) -> bool:
        """Only natural expiry can remove a marker from a later sign-in."""
        current = request.cookies.get(GENERATION)
        if current is not None:
            return current == bound
        if bound == "":
            return True
        if not isinstance(bound, str):
            return False
        try:
            marker = self.marker.loads(bound)
        except BadData:
            return False
        deadline = marker.get("expires_at") if isinstance(marker, dict) else None
        return type(deadline) in (int, float) and time() >= deadline

    def start(self, request, response, state, target):
        response.set_cookie(
            self._name(state),
            self.attempt.dumps(
                {
                    "state": state,
                    "target": target,
                    "generation": request.cookies.get(GENERATION, ""),
                }
            ),
            max_age=ATTEMPT_LIFETIME,
            **COOKIE_FLAGS,
        )

    def lookup(self, request):
        states = request.query_params.getlist("state")
        if len(states) != 1 or not states[0] or request.cookies.get(RETRY):
            return None
        name = self._name(states[0])
        try:
            attempt = self.attempt.loads(
                request.cookies.get(name, ""), max_age=ATTEMPT_LIFETIME
            )
        except BadData:
            return None
        if (
            not isinstance(attempt, dict)
            or attempt.get("state") != states[0]
            or not isinstance(attempt.get("target"), str)
            or not self.same_generation(request, attempt.get("generation"))
        ):
            return None
        return name, attempt["target"]

    def pending_child(self, request, broker):
        try:
            payload = self.retry.loads(request.cookies[RETRY])
            return StaffSession.bound(
                payload, broker=broker, subject=payload["subject"]
            )
        except StaffSessionEnded:
            return None
        except (BadData, KeyError, TypeError) as exc:
            raise InvalidCredentials("Invalid logout retry") from exc

    def logout(
        self, request: Request, response: Response, *, retry: StaffSession | None = None
    ):
        # Rotating the generation also cancels starts whose response is still in flight.
        for name in request.cookies:
            if re.fullmatch(ATTEMPT_PREFIX + "[0-9a-f]{64}", name):
                response.delete_cookie(name, **COOKIE_FLAGS)
        # Keep the marker across a browser restart until an in-flight attempt
        # and any workforce cookie it can issue have both expired.
        lifetime = ATTEMPT_LIFETIME + request.state.bloom_browser.sessions.lifetime
        response.set_cookie(
            GENERATION,
            self.marker.dumps(
                {
                    "nonce": secrets.token_urlsafe(32),
                    "expires_at": time() + lifetime,
                }
            ),
            max_age=lifetime,
            **COOKIE_FLAGS,
        )
        if retry is None:
            response.delete_cookie(RETRY, **COOKIE_FLAGS)
        else:
            response.set_cookie(
                RETRY,
                self.retry.dumps(retry.model_dump()),
                max_age=max(0, retry.expires_at - int(time())),
                **COOKIE_FLAGS,
            )
