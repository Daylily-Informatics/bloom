"""Request fixtures for the released Bloom application."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from bloom_lims.api.v1 import atlas_staff, dependencies, labware
from bloom_lims.auth.rbac import ENABLE_ATLAS_API_GROUP, Role


@pytest.fixture
def bloom_client():
    from bloom_lims.app import create_app

    with TestClient(
        create_app(), base_url="https://localhost:8912", follow_redirects=False
    ) as client:
        yield client


@pytest.fixture
def sign_in(monkeypatch):
    """Supply the authenticated principal at the session boundary, retaining role checks."""

    def authenticate(role=Role.READ_WRITE, *, groups=(), token=False):
        principal = str(uuid4())
        user = dependencies.APIUser(
            email="operator@staff.example.invalid",
            tenant_id=uuid4(),
            user_id=principal,
            actor_issuer="https://identity.example.test",
            actor_subject=principal,
            roles=[role],
            groups=list(groups),
            auth_source="token" if token else "session",
            is_service_account=token,
        )
        monkeypatch.setattr(dependencies, "authenticate_session", lambda request: user)
        return user

    return authenticate


@pytest.fixture
def storage(monkeypatch):
    """Keep Bloom attribution, schema validation, services and HTTP error handling."""
    session = MagicMock()
    factory = MagicMock(return_value=nullcontext(session))
    monkeypatch.setattr(labware, "database_session", factory)
    return factory


@pytest.fixture
def atlas_request(sign_in, monkeypatch):
    caller = sign_in(groups=[ENABLE_ATLAS_API_GROUP], token=True)
    broker = SimpleNamespace(
        service_id="bloom",
        service_token="fixture",
        login_url="https://login.example.test",
        handoff_exchange_url="https://login.example.test/introspect",
        ca_bundle=None,
    )
    monkeypatch.setattr(
        atlas_staff,
        "get_settings",
        lambda: SimpleNamespace(
            auth=SimpleNamespace(mode="external_broker", external_broker=broker)
        ),
    )
    claims = {
        "calling_service": "atlas",
        "operation": "bloom.atlas-tube.browse",
        "operation_id": str(uuid4()),
        "resource": "tube-list",
        "user": {
            "email": "operator@staff.example.invalid",
            "canonical_user_id": str(uuid4()),
            "email_verified": True,
            "verification_state": "verified",
            "groups": ["daylily:internal-user"],
        },
        "accession_staff_scope": {
            "custody_tenant_id": str(caller.tenant_id),
            "all_customers": False,
            "customer_tenant_ids": [str(uuid4())],
        },
    }
    post = AsyncMock(
        side_effect=lambda *args, **kwargs: httpx.Response(200, json=claims)
    )
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    service = Mock(tenant_id=caller.tenant_id)
    service.browse_tubes.return_value = {"items": []}
    service.tube_identity.return_value = {"name": "sample"}
    service.material_placement.return_value = None
    read = Mock(side_effect=lambda staff, operation: operation(service))
    monkeypatch.setattr(atlas_staff, "staff_read", read)
    return claims, post, read, service
