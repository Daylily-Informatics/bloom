"""The current Atlas lookup must fail closed on an unavailable or mismatched delegation."""

from uuid import uuid4

import httpx
import pytest

from bloom_lims.api.v1 import atlas_staff

TUBES = "/api/v1/atlas/tubes"


@pytest.mark.parametrize(
    ("broker_code", "expected"),
    [(401, 401), (403, 403), (404, 503), (429, 503), (500, 503), (503, 503)],
)
def test_rejected_delegation_does_not_expose_tubes(
    bloom_client, atlas_request, broker_code, expected
):
    _, post, read, _ = atlas_request
    post.side_effect = None
    post.return_value = httpx.Response(broker_code)
    result = bloom_client.get(TUBES, headers={"X-DAYLILY-Delegation": "delegated"})
    assert result.status_code == expected
    read.assert_not_called()


def test_login_timeout_does_not_serve_cached_or_unscoped_rows(
    bloom_client, atlas_request
):
    _, post, read, _ = atlas_request
    post.side_effect = httpx.ReadTimeout("Login unavailable")
    result = bloom_client.get(TUBES, headers={"X-DAYLILY-Delegation": "delegated"})
    assert result.status_code == 503
    read.assert_not_called()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("calling_service", "unknown"),
        ("operation", "bloom.atlas-tube.identity"),
        ("resource", "other-tube"),
        ("operation_id", ""),
        ("user.email_verified", False),
        ("user.groups", []),
        ("user.verification_state", "pending"),
        ("user.canonical_user_id", ""),
        ("user.email", "invalid@example.test"),
        ("accession_staff_scope.custody_tenant_id", str(uuid4())),
        ("accession_staff_scope.all_customers", "true"),
    ],
)
def test_staff_claims_must_match_request_and_custody_tenant(
    bloom_client, atlas_request, field, value
):
    claims, _, read, _ = atlas_request
    parent, _, key = field.rpartition(".")
    (claims[parent] if parent else claims)[key] = value
    response = bloom_client.get(TUBES, headers={"X-DAYLILY-Delegation": "delegated"})
    assert response.status_code == 403
    read.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "status"),
    [(LookupError, 404), (PermissionError, 403), (ValueError, 409)],
)
def test_lookup_maps_storage_errors(monkeypatch, failure, status):
    from types import SimpleNamespace

    from fastapi import HTTPException

    def unavailable(**kwargs):
        raise failure("unavailable")

    monkeypatch.setattr(atlas_staff, "get_tapdb_db_config", dict)
    monkeypatch.setattr(atlas_staff, "database_session", unavailable)
    staff = SimpleNamespace(
        scope=SimpleNamespace(custody_tenant_id=uuid4()), actor=object()
    )
    with pytest.raises(HTTPException) as error:
        atlas_staff.staff_read(staff, lambda service: service.browse_tubes())
    assert error.value.status_code == status
