"""Atlas staff access requires both the Bloom token and a scoped Login delegation."""

import pytest

from bloom_lims.auth.rbac import ENABLE_ATLAS_API_GROUP

TUBES = "/api/v1/atlas/tubes"


@pytest.mark.parametrize(
    ("token", "groups", "status"),
    [
        (False, [ENABLE_ATLAS_API_GROUP], 401),
        (True, [], 403),
        (True, [ENABLE_ATLAS_API_GROUP], 401),
    ],
)
def test_atlas_requires_credential_group_and_delegation(
    bloom_client, sign_in, token, groups, status
):
    sign_in(token=token, groups=groups)
    assert bloom_client.get(TUBES).status_code == status


def test_scoped_atlas_tube_list(bloom_client, atlas_request):
    claims, post, read, service = atlas_request
    response = bloom_client.get(
        TUBES, params={"limit": 8}, headers={"X-DAYLILY-Delegation": "delegated"}
    )
    assert response.status_code == 200
    assert response.json() == {"items": []}
    delegation = post.await_args.kwargs["json"]["delegation"]
    assert delegation == {
        "action": "introspect",
        "operation": claims["operation"],
        "resource": "tube-list",
        "credential": "delegated",
    }
    staff = read.call_args.args[0]
    assert staff.scope.custody_tenant_id == service.tenant_id
    assert staff.actor.actor_subject == claims["user"]["canonical_user_id"]
    assert staff.actor.operation_id == claims["operation_id"]
    service.browse_tubes.assert_called_once_with(
        limit=8, after_created_at=None, after_euid=None
    )


def test_scoped_tube_identity_uses_the_selected_resource(bloom_client, atlas_request):
    claims, post, _, service = atlas_request
    claims.update(operation="bloom.atlas-tube.identity", resource="tube-fixture")
    response = bloom_client.get(
        f"{TUBES}/tube-fixture", headers={"X-DAYLILY-Delegation": "delegated"}
    )
    assert response.status_code == 200
    assert post.await_args.kwargs["json"]["delegation"]["resource"] == "tube-fixture"
    assert response.json()["custody_tenant_id"] == str(service.tenant_id)
    service.tube_identity.assert_called_once_with("tube-fixture")
    service.material_placement.assert_called_once_with("tube-fixture")


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"after_euid": "tube-fixture"},
        {"after_created_at": "2026-12-01T12:00:00Z"},
        {"after_euid": "tube-fixture", "after_created_at": "2026-12-01T12:00:00"},
    ],
)
def test_invalid_cursor_never_reaches_login(bloom_client, atlas_request, params):
    _, post, read, _ = atlas_request
    assert (
        bloom_client.get(
            TUBES, params=params, headers={"X-DAYLILY-Delegation": "delegated"}
        ).status_code
        == 422
    )
    post.assert_not_awaited()
    read.assert_not_called()
