"""Authenticated Bloom workspaces and browser entry points."""

from urllib.parse import parse_qs, urlsplit

import pytest


@pytest.mark.parametrize(
    "path",
    ["/", "/lab-actions", "/bench", "/objects/fixture", "/help", "/dindex2?depth=2"],
)
def test_login_preserves_destination(bloom_client, path):
    response = bloom_client.get(path)
    assert response.status_code == 307
    destination = urlsplit(response.headers["location"])
    assert destination.path == "/login"
    assert parse_qs(destination.query)["next"] == [path]


@pytest.mark.parametrize(
    ("url", "marker"),
    [
        ("/", "labware_dashboard.js"),
        ("/lab-actions", "labware_actions.js"),
        ("/bench", "Bench queues"),
        ("/objects/fixture", "labware_object.js"),
        ("/help", "Bloom help"),
    ],
)
def test_workspace_renders_the_current_page(bloom_client, sign_in, url, marker):
    sign_in()
    response = bloom_client.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert marker in response.text
    assert 'data-daylily-service="bloom"' in response.text


@pytest.mark.parametrize(
    "name", ["labware_api", "labware_dashboard", "labware_actions", "labware_object"]
)
def test_workspace_javascript_is_served(bloom_client, name):
    response = bloom_client.get(f"/static/js/{name}.js")
    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


def test_login_page_and_logout_alias_preserve_browser_flow(bloom_client):
    page = bloom_client.get("/login", params={"next": "/bench"})
    assert page.status_code == 200
    assert "/auth/login?next=/bench" in page.text
    logout = bloom_client.get("/logout")
    assert logout.status_code == 303
    assert logout.headers["location"] == "/auth/logout"


@pytest.mark.parametrize("route", ["/auth/callback", "/oauth_callback"])
def test_callback_aliases_require_a_code(bloom_client, route):
    result = bloom_client.get(route)
    assert result.status_code == 303
    assert urlsplit(result.headers["location"]).path == "/auth/error"
    assert parse_qs(urlsplit(result.headers["location"]).query)["reason"] == [
        "missing_code"
    ]
    # Authorization-code callbacks are GET only. A POST cannot redeem a code.
    assert bloom_client.post(route, content=b"{").status_code == 405
