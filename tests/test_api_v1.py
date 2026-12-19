"""Published API discovery, access and the retirement of pre-vlfg-7 endpoints."""

import pytest

from bloom_lims import __version__
from bloom_lims.auth.rbac import Role


def test_api_v1_info(bloom_client):
    response = bloom_client.get("/api/v1/")
    assert response.status_code == 200
    info = response.json()
    assert info["version"] == __version__
    assert info["deployment_contract"] == "vlfg-7"
    assert info["endpoints"] == {
        "labware": "/api/v1/labware",
        "lab_actions": "/api/v1/lab-actions/labware",
        "auth": "/api/v1/auth",
        "user_tokens": "/api/v1/user-tokens",
        "admin_appointments": "/api/v1/admin/appointments/{action}",
        "admin_auth": "/api/v1/admin/groups",
        "printing": "/api/v1/printing",
        "native_templates": "/tapdb/api/templates",
        "saved_queries": "/tapdb/api/saved-queries",
        "dag_views": "/tapdb/api/dag-views",
    }


@pytest.mark.parametrize(
    "route",
    [
        "objects",
        "containers",
        "content",
        "workflows",
        "worksets",
        "templates",
        "subjects",
        "lineages",
        "stats",
        "search",
        "search/v2",
        "bulk/containers",
        "external/atlas/beta/runs",
    ],
)
def test_retired_api_routes_are_absent(bloom_client, route):
    assert bloom_client.get(f"/api/v1/{route}").status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "auth/me",
        "labware/catalog",
        "labware/bench/items",
        "printing/status",
        "atlas/tubes",
    ],
)
def test_private_routes_require_an_identity(bloom_client, path):
    response = bloom_client.get(f"/api/v1/{path}")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("role", [Role.READ_ONLY, Role.READ_WRITE, Role.ADMIN])
def test_current_user_reports_native_scope(bloom_client, sign_in, role):
    user = sign_in(role)
    response = bloom_client.get("/api/v1/auth/me")
    assert response.status_code == 200
    data = response.json()
    assert data["tenant_id"] == str(user.tenant_id)
    assert data["id"] == user.user_id
    assert data["role"] == role
    assert data["permissions"] == user.permissions


@pytest.mark.parametrize(
    "path",
    [
        "objects",
        "materials",
        "placements",
        "properties",
        "external-references",
        "workset-members",
        "transfers",
        "runs",
    ],
)
def test_declared_actions_are_write_only(bloom_client, path):
    paths = bloom_client.app.openapi()["paths"]
    assert "post" in paths[f"/api/v1/lab-actions/labware/{path}"]
    assert (
        f"/api/v1/labware/{path}" not in paths
        or "post" not in paths[f"/api/v1/labware/{path}"]
    )


def test_public_liveness_and_api_version(bloom_client):
    live = bloom_client.get("/health/live")
    assert live.status_code == 200
    assert live.json()["status"] == "alive"
    assert bloom_client.app.openapi()["info"]["version"] == __version__


@pytest.mark.parametrize(
    "route",
    [
        "equipment",
        "files",
        "file-sets",
        "actions",
        "batch",
        "tasks",
        "tracking",
        "objects/create",
        "actions/execute",
        "auth/logout",
        "external/atlas/beta/pools",
    ],
)
def test_previous_write_routes_are_unmounted(bloom_client, route):
    assert bloom_client.post(f"/api/v1/{route}", json={}).status_code == 404
