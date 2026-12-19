"""Broker callbacks use Cognito 4 signed cookies with native tenant membership."""

from copy import copy
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from bloom_lims import config
from bloom_lims.api.v1 import dependencies
from bloom_lims.app import create_app
from bloom_lims.auth import native
from bloom_lims.gui import staff_session
from bloom_lims.gui.deps import require_auth
from bloom_lims.gui.routes import auth
from bloom_lims.gui.web_session import COOKIE

ORIGIN = "https://localhost:8912"
POST = {"Origin": ORIGIN}


@pytest.fixture
def broker(monkeypatch):
    settings = config.get_settings().auth
    monkeypatch.setattr(settings, "mode", "external_broker")
    monkeypatch.setattr(
        settings,
        "external_broker",
        config.ExternalBrokerSettings(
            login_url="https://login.example.test/login",
            handoff_exchange_url="https://login.example.test/exchange",
            service_id="bloom",
            service_token="fixture",
            callback_url="https://localhost:8912/auth/daylily/callback",
            logout_url="https://login.example.test/logout",
        ),
    )
    tenant, subject = uuid4(), str(uuid4())
    user = dict(
        email="operator@staff.example.invalid",
        canonical_user_id=subject,
        tenant_id=str(tenant),
        groups=["staff"],
        email_verified=True,
    )
    child = {
        "service": "bloom",
        "subject": subject,
        "child_id": "fixture-child",
        "expires_at": int(time()) + 1200,
    }
    exchange = AsyncMock(
        return_value={"service": "bloom", "user": user, "staff_session": child}
    )
    monkeypatch.setattr(auth, "_exchange_external_broker_handoff", exchange)
    resolved = SimpleNamespace(
        actor_issuer=settings.external_broker.login_url,
        actor_subject=subject,
        tenant_id=tenant,
        principal_euid="fixture-principal",
        roles=["READ_ONLY"],
        groups=["staff"],
        email=user["email"],
    )
    membership = Mock(return_value=resolved)
    monkeypatch.setattr(native, "resolve_verified_identity", membership)
    monkeypatch.setattr(dependencies, "resolve_verified_identity", membership)
    operations = []
    errors = []

    def send(url, *, json, headers, **kwargs):
        assert url == settings.external_broker.handoff_exchange_url
        assert headers == {
            "Authorization": "Bearer fixture",
            "X-DAYLILY-Service-ID": "bloom",
        }
        assert kwargs["follow_redirects"] is False
        op = json["session"]
        operations.append(op)
        if errors:
            return errors.pop(0)
        if op["action"] == "revoke":
            return httpx.Response(
                200, json={"child_id": op["child_id"], "status": "revoked"}
            )
        return httpx.Response(200, json={"staff_session": child})

    monkeypatch.setattr(staff_session.httpx, "post", send)
    app = create_app()

    @app.get("/fixture-staff")
    @app.post("/fixture-staff")
    def protected(request: Request):
        return require_auth(request)

    @app.get("/api/fixture-staff")
    def private_read(user=Depends(dependencies.require_read)):
        return user.dict()

    @app.post("/api/fixture-write")
    def private_write(user=Depends(dependencies.require_write)):
        return user.dict()

    subapp = FastAPI()
    subapp.add_api_route("/fixture", private_read)
    app.mount("/fixture-mount", subapp)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        client.operations = operations
        client.errors = errors
        yield client, exchange, membership, user


def _callback(client, target="/work"):
    response = client.get("/auth/login", params={"next": target})
    assert response.status_code == 303
    query = parse_qs(urlsplit(response.headers["location"]).query)
    return client.get(
        "/auth/daylily/callback", params={"state": query["state"][0], "code": "fixture"}
    )


def test_broker_session_requires_membership_and_verified_identity(broker):
    client, exchange, membership, user = broker
    result = _callback(client)
    assert result.status_code == 303 and result.headers["location"] == "/work"
    assert COOKIE in result.cookies
    assert (
        "HttpOnly" in result.headers["set-cookie"]
        and "Secure" in result.headers["set-cookie"]
    )
    assert result.headers["cache-control"] == "no-store"
    exchange.assert_awaited_once_with("fixture")
    assert str(membership.call_args.kwargs["tenant_id"]) == user["tenant_id"]
    assert membership.call_args.kwargs["subject"] == user["canonical_user_id"]
    form = client.get("/auth/logout")
    assert 'method="post" action="/auth/logout"' in form.text
    assert form.headers["referrer-policy"] == "same-origin"
    assert client.post("/auth/logout", headers={"Origin": "null"}).status_code == 403
    assert client.post("/auth/logout").status_code == 403
    assert not client.operations and COOKIE in client.cookies
    assert (
        client.post("/auth/logout", headers=POST).headers["location"] == "/signed-out"
    )
    assert client.operations == [
        {
            "action": "revoke",
            "child_id": "fixture-child",
            "subject": user["canonical_user_id"],
        }
    ]
    assert COOKIE not in client.cookies
    page = client.get("/signed-out")
    assert page.status_code == 200 and 'href="/auth/login"' in page.text


@pytest.mark.parametrize(
    "change",
    [
        {"email_verified": False},
        {"tenant_id": ""},
        {"email": "operator@untrusted.test"},
        {"groups": "staff"},
    ],
)
def test_broker_rejects_nonworkforce_identity(broker, change):
    client, exchange, membership, user = broker
    user.update(change)
    result = _callback(client)
    assert "not_authorized" in result.headers["location"]
    membership.assert_not_called()
    assert COOKIE not in result.cookies


def test_broker_denied_membership_and_state(broker):
    client, exchange, membership, _ = broker
    result = client.get("/auth/daylily/callback?state=unbound&code=fixture")
    assert "invalid_state" in result.headers["location"]
    exchange.assert_not_called()
    membership.side_effect = PermissionError("No local role")
    assert "not_authorized" in _callback(client).headers["location"]
    assert COOKIE not in client.cookies


@pytest.mark.parametrize(
    "path", ["//untrusted.test", "/%2Funtrusted.test", "/%5Cuntrusted.test"]
)
def test_only_local_redirects(broker, path):
    assert _callback(broker[0], path).headers["location"] == "/"


def _starts(client, *paths):
    requests = [
        client.build_request("GET", "/auth/login", params={"next": path})
        for path in paths
    ]
    states = []
    for request in requests:
        response = client.send(request)
        query = parse_qs(urlsplit(response.headers["location"]).query)
        assert query["service"] == ["bloom"]
        header = response.headers["set-cookie"]
        assert all(
            value in header
            for value in ("Secure", "HttpOnly", "SameSite=lax", "Path=/", "Max-Age=300")
        )
        assert "Domain=" not in header and "__Host-bloom-handoff" not in header
        states.append(query["state"][0])
    return states


def _finish(client, state):
    return client.get(
        "/auth/daylily/callback", params={"state": state, "code": "fixture"}
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_overlapping_sign_ins_and_replays_preserve_current_account_and_other_attempts(
    broker, reverse
):
    client, exchange, membership, user = broker
    paths = ["/first", "/second"]
    states = _starts(client, *paths)
    order = [1, 0] if reverse else [0, 1]
    for index in order:
        exchange.return_value["staff_session"]["child_id"] = f"child-{index}"
        assert _finish(client, states[index]).headers["location"] == paths[index]
        assert client.get("/fixture-staff").json()["tenant_id"] == user["tenant_id"]
        active = client.cookies[COOKIE]
        assert "invalid_state" in _finish(client, states[index]).headers["location"]
        assert client.cookies[COOKIE] == active
    assert exchange.await_count == 2
    user["tenant_id"] = str(uuid4())
    assert "not_authorized" in _callback(client).headers["location"]
    assert client.cookies[COOKIE] == active


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        {"service": "atlas"},
        {"subject": "another-user"},
        {"expires_at": 1},
        {"expires_at": "tomorrow"},
    ],
)
def test_unbound_expired_and_cross_service_children_are_not_sessions(broker, value):
    client, exchange, membership, _ = broker
    if value:
        exchange.return_value["staff_session"].update(value)
    else:
        exchange.return_value["staff_session"] = value
    assert _callback(client).headers["location"].startswith("/auth/error")
    assert COOKIE not in client.cookies
    membership.assert_not_called()


@pytest.mark.parametrize(
    "field", ["access_purpose", "recipient_identity", "buyer_identity"]
)
def test_only_staff_handoffs_can_establish_bloom_identity(broker, field):
    client, exchange, membership, _ = broker
    exchange.return_value[field] = "other"
    assert "not_authorized" in _callback(client).headers["location"]
    membership.assert_not_called()


def test_introspection_precedes_native_role_authorization_including_mounted_app(broker):
    client, _, membership, user = broker
    _callback(client)
    for path in ("/fixture-staff", "/api/fixture-staff", "/fixture-mount/fixture"):
        assert client.get(path).json()["roles"] == ["READ_ONLY"]
    assert client.post("/api/fixture-write").status_code == 403
    membership.return_value.roles = ["READ_WRITE"]
    assert client.post("/api/fixture-write").status_code == 200
    membership.return_value.principal_euid = "changed-principal"
    assert client.get("/api/fixture-staff").status_code == 403
    assert (
        client.operations
        == [
            {
                "action": "introspect",
                "child_id": "fixture-child",
                "subject": user["canonical_user_id"],
            }
        ]
        * 6
    )


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (401, {"detail": "invalid service credential"}, 503),
        (403, {"detail": "staff_access_denied"}, 403),
        (503, {"detail": "staff_session_unavailable"}, 503),
        (200, {"staff_session": {}}, 503),
    ],
)
def test_refusal_or_outage_never_claims_the_user_signed_out(
    broker, status, body, expected
):
    client, _, membership, _ = broker
    _callback(client)
    active = client.cookies[COOKIE]
    client.errors.append(httpx.Response(status, json=body))
    denied = client.get("/fixture-staff")
    assert denied.status_code == expected and "location" not in denied.headers
    assert client.cookies[COOKIE] == active and membership.call_count == 1
    assert client.get("/fixture-staff").status_code == 200


@pytest.mark.parametrize(
    "method,path,expected",
    [
        ("GET", "/fixture-staff?private=discard", 303),
        ("POST", "/fixture-staff", 401),
        ("GET", "/api/fixture-staff", 401),
    ],
)
def test_parent_revocation_applies_on_next_access_without_replaying_a_write(
    broker, method, path, expected
):
    client, _, membership, _ = broker
    _callback(client)
    client.errors.append(httpx.Response(401, json={"detail": "staff_session_ended"}))
    response = client.request(method, path)
    assert response.status_code == expected and COOKIE not in client.cookies
    assert membership.call_count == 1 and len(client.operations) == 1
    if expected == 303:
        assert response.headers["location"] == "/login?next=/fixture-staff"
    else:
        assert "location" not in response.headers


def test_explicit_bearer_does_not_inherit_or_depend_on_the_cookie(broker, monkeypatch):
    client, _, membership, _ = broker
    _callback(client)
    machine = dependencies.APIUser.from_identity(
        membership.return_value,
        auth_source="token",
        token_scope="internal_ro",
        token_id="fixture-service",
    )
    monkeypatch.setattr(
        dependencies, "_authenticate_bloom_token", lambda request, token: machine
    )
    headers = {"Authorization": "Bearer " + dependencies.TOKEN_PREFIX + "fixture"}
    assert (
        client.get("/api/fixture-staff", headers=headers).json()["auth_source"]
        == "token"
    )
    assert client.post("/api/fixture-write", headers=headers).status_code == 403
    assert client.operations == []


def test_local_sign_out_cancels_pending_starts_and_retries_only_unconfirmed_revocation(
    broker,
):
    client, exchange, _, _ = broker
    _callback(client)
    (pending,) = _starts(client, "/work")
    delayed = next(
        copy(cookie)
        for cookie in client.cookies.jar
        if cookie.name.startswith(staff_session.ATTEMPT_PREFIX)
    )
    client.errors.append(
        httpx.Response(200, json={"status": "revoked", "child_id": "different"})
    )
    failed = client.post("/auth/logout", headers=POST)
    assert failed.status_code == 503 and "Retry sign-out" in failed.text
    assert failed.headers["referrer-policy"] == "same-origin"
    assert COOKIE not in client.cookies and delayed.name not in client.cookies
    assert staff_session.RETRY in client.cookies
    assert "Retry sign-out" in client.get("/signed-out").text
    assert client.get("/auth/login").headers["location"] == "/auth/logout"
    assert (
        client.post("/auth/logout", headers=POST).headers["location"] == "/signed-out"
    )
    assert (
        client.operations[0] == client.operations[1]
        and staff_session.RETRY not in client.cookies
    )
    client.cookies.jar.set_cookie(delayed)
    assert "invalid_state" in _finish(client, pending).headers["location"]
    assert exchange.await_count == 1


@pytest.mark.parametrize("rotated_before", [False, True])
def test_already_exchanged_callback_arriving_after_logout_cannot_restore_access(
    broker, rotated_before
):
    client, exchange, _, _ = broker
    if rotated_before:
        assert client.post("/auth/logout", headers=POST).status_code == 303
    assert _callback(client).status_code == 303
    active = copy(next(c for c in client.cookies.jar if c.name == COOKIE))
    exchange.return_value["staff_session"]["child_id"] = "delayed-child"
    delayed = _callback(client)
    assert (
        delayed.status_code == 303 and staff_session.GENERATION not in delayed.cookies
    )
    # The logout request was sent before the delayed callback response arrived.
    client.cookies.jar.set_cookie(active)
    assert client.post("/auth/logout", headers=POST).status_code == 303
    assert client.operations[-1]["child_id"] == "fixture-child"
    client.cookies.extract_cookies(delayed)
    assert client.get("/fixture-mount/fixture").status_code == 401
    assert COOKIE not in client.cookies and len(client.operations) == 1
    assert _callback(client).status_code == 303
    assert client.get("/fixture-staff").status_code == 200


@pytest.mark.parametrize("marker", ["removed-early", "expired", "replaced"])
def test_exit_marker_expiry_preserves_later_session_and_pending_sign_in(
    broker, monkeypatch, marker
):
    client, exchange, _, _ = broker
    lifetime = client.app.state.bloom_browser.sessions.lifetime
    deadline = int(time()) + 30
    clock = deadline - lifetime - staff_session.ATTEMPT_LIFETIME
    monkeypatch.setattr(staff_session, "time", lambda: clock)
    assert client.post("/auth/logout", headers=POST).status_code == 303

    clock = deadline - 30
    assert _callback(client).status_code == 303
    (state,) = _starts(client, "/work")
    if marker == "replaced":
        saved = [
            copy(c) for c in client.cookies.jar if c.name != staff_session.GENERATION
        ]
        assert client.post("/auth/logout", headers=POST).status_code == 303
        for cookie in saved:
            client.cookies.jar.set_cookie(cookie)
    else:
        client.cookies.delete(staff_session.GENERATION)
    clock = deadline - 1 if marker == "removed-early" else deadline
    if marker == "expired":
        assert client.get("/fixture-mount/fixture").status_code == 200
        response = _finish(client, state)
        assert response.headers["location"] == "/work"
        assert staff_session.GENERATION not in response.cookies
        assert client.get("/fixture-staff").status_code == 200
    else:
        count = len(client.operations)
        assert client.get("/fixture-mount/fixture").status_code == 401
        assert "invalid_state" in _finish(client, state).headers["location"]
        assert len(client.operations) == count and exchange.await_count == 1
