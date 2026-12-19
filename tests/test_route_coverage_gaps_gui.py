"""Exercise the published GUI shell, role boundaries and current graph entry point."""

import json
import re

import pytest

from bloom_lims.auth.rbac import Role


@pytest.mark.parametrize("path", ["/", "/lab-actions", "/bench", "/objects/fixture"])
@pytest.mark.parametrize(
    ("role", "write", "admin"),
    [
        (Role.READ_ONLY, False, False),
        (Role.READ_WRITE, True, False),
        (Role.ADMIN, True, True),
    ],
)
def test_page_uses_published_endpoints_and_role(
    bloom_client, sign_in, path, role, write, admin
):
    sign_in(role)
    response = bloom_client.get(path)
    assert response.status_code == 200
    config = re.search(
        r'<script id="labware-api-config" type="application/json">(.*?)</script>',
        response.text,
        re.S,
    )
    assert config
    assert json.loads(config[1]) == {
        "openapi_path": bloom_client.app.openapi_url,
        "labware_api_base": "/api/v1/labware",
        "lab_actions_api_base": "/api/v1/lab-actions/labware",
        "printing_api_base": "/api/v1/printing",
        "can_write": write,
        "can_admin": admin,
    }
    if path == "/bench":
        assert ('id="manual-open"' in response.text) == write


@pytest.mark.parametrize(
    "params", [{"depth": -1}, {"depth": 13}, {"max_nodes": 0}, {"max_nodes": 2001}]
)
def test_graph_rejects_out_of_bounds_requests(bloom_client, sign_in, params):
    sign_in()
    assert bloom_client.get("/dindex2", params=params).status_code == 422


def test_graph_uses_labware_projection_and_saved_views(bloom_client, sign_in):
    sign_in()
    response = bloom_client.get("/dindex2?depth=1&max_nodes=10")
    assert response.status_code == 200
    assert "/api/v1/labware/graph" in response.text
    assert "/tapdb/api" in response.text


@pytest.mark.parametrize(
    "path",
    [
        "/dindex",
        "/query_by_euids",
        "/cogs",
        "/create_from_template",
        "/queue_details",
        "/file_set_urls",
        "/euid_details",
        "/modern/search",
    ],
)
def test_removed_views_do_not_offer_an_alternate_write_path(
    bloom_client, sign_in, path
):
    sign_in()
    assert bloom_client.get(path).status_code == 404
