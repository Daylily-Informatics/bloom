"""Cognito 4 direct browser flow, isolated from the identity issuer."""

from urllib.parse import parse_qs, urlparse

import pytest
from daylily_auth_cognito.browser import Cognito
from daylily_auth_cognito.errors import InvalidCredentials

from bloom_lims.config import get_settings
from bloom_lims.gui.web_session import LoginTransactions


def test_configured_client_pkce_and_one_use(bloom_client, monkeypatch):
    auth = get_settings().auth
    result = bloom_client.get("/auth/login?next=/work")
    assert result.status_code == 303
    parsed = urlparse(result.headers["location"])
    assert parsed.hostname == auth.cognito_domain
    query = parse_qs(parsed.query)
    assert query["client_id"] == [auth.cognito_client_id]
    assert query["response_type"] == ["code"]
    assert query["redirect_uri"] == [auth.cognito_redirect_uri]
    assert query["scope"] == [" ".join(auth.cognito_scopes)]
    assert query["code_challenge_method"] == ["S256"]
    called = []

    def failed_exchange(_provider, params):
        called.append(params)
        raise InvalidCredentials("Expired test code")

    monkeypatch.setattr(Cognito, "_redeem", failed_exchange)
    for _ in range(2):
        response = bloom_client.get(
            "/auth/callback", params={"state": query["state"][0], "code": "fixture"}
        )
        assert response.status_code == 303
        assert "invalid_cognito_token" in response.headers["location"]
    assert len(called) == 1
    assert called[0]["code_verifier"]


def test_no_login_state_and_no_posted_tokens(bloom_client):
    assert (
        "invalid_cognito_token"
        in bloom_client.get("/auth/callback?state=other&code=fixture").headers[
            "location"
        ]
    )
    assert (
        bloom_client.post(
            "/auth/callback", json={"access_token": "fixture"}
        ).status_code
        == 405
    )


def test_configured_logout(bloom_client):
    auth = get_settings().auth
    target = urlparse(bloom_client.post("/auth/logout").headers["location"])
    assert target.hostname == auth.cognito_domain
    assert parse_qs(target.query)["logout_uri"] == [auth.cognito_logout_redirect_uri]


def test_transaction_store_is_private(tmp_path):
    path = tmp_path / "login.sqlite"
    LoginTransactions(path)
    assert path.stat().st_mode & 0o077 == 0
    path.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        LoginTransactions(path)
