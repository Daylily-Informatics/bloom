from __future__ import annotations

import re

from fastapi.testclient import TestClient

from bloom_lims.app import create_app
from bloom_lims.domain_access import (
    build_allowed_origin_regex,
    build_trusted_hosts,
    is_allowed_origin,
)


def test_bloom_allows_approved_origin_preflight() -> None:
    app = create_app()

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.options(
            "/",
            headers={
                "Origin": "https://portal.services.example.invalid",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert response.status_code == 200
    assert (
        response.headers["access-control-allow-origin"]
        == "https://portal.services.example.invalid"
    )


def test_bloom_rejects_disallowed_origin() -> None:
    app = create_app()

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.options(
            "/",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert response.status_code == 403
    assert response.text == "Origin not allowed"


def test_bloom_rejects_disallowed_host() -> None:
    app = create_app()

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/", headers={"host": "evil.example.com"}, follow_redirects=False
        )

    assert response.status_code == 400


def test_domain_access_allows_explicit_dns_and_ip_hosts() -> None:
    configured_hosts = ["bloom.science.example.invalid", "192.0.2.67", "2001:db8::1234"]

    assert "bloom.science.example.invalid" in build_trusted_hosts(
        allow_local=False,
        additional_hosts=configured_hosts,
    )
    assert "192.0.2.67" in build_trusted_hosts(
        allow_local=False,
        additional_hosts=configured_hosts,
    )
    assert "[2001:db8::1234]" in build_trusted_hosts(
        allow_local=False,
        additional_hosts=configured_hosts,
    )
    assert is_allowed_origin(
        "https://bloom.science.example.invalid",
        allow_local=False,
        additional_hosts=configured_hosts,
    )
    assert is_allowed_origin(
        "https://192.0.2.67:8912",
        allow_local=False,
        additional_hosts=configured_hosts,
    )
    assert re.fullmatch(
        build_allowed_origin_regex(
            allow_local=False,
            additional_hosts=configured_hosts,
        ),
        "https://[2001:db8::1234]:8912",
    )


def test_domain_access_allows_explicit_localhost_in_production_mode() -> None:
    assert is_allowed_origin(
        "http://localhost:8912",
        allow_local=False,
        additional_hosts=["localhost"],
    )


def test_only_supplied_suffixes_admit_subdomains() -> None:
    domains = ["example.test"]
    hosts = build_trusted_hosts(allow_local=False, approved_domains=domains)
    assert hosts == ["example.test", "*.example.test"]
    pattern = build_allowed_origin_regex(allow_local=False, approved_domains=domains)
    for origin, allowed in (
        ("https://example.test", True),
        ("https://bloom.example.test", True),
        ("https://otherexample.test", False),
        ("http://bloom.example.test", False),
        ("https://portal.services.example.invalid", False),
    ):
        assert (
            is_allowed_origin(origin, allow_local=False, approved_domains=domains)
            is allowed
        )
        assert bool(re.fullmatch(pattern, origin)) is allowed
