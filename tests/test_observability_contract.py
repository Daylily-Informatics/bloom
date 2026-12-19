from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
from fastapi.testclient import TestClient

from bloom_lims import __version__
from bloom_lims.app import create_app
from bloom_lims.config import get_settings
from bloom_lims.observability import (
    EndpointRollup,
    ProjectionMetadata,
    _percentile,
    base_frame,
)

app = create_app()


@pytest.fixture(autouse=True)
def operator(sign_in):
    sign_in(token=True)


def _schema_root() -> Path:
    return Path(os.environ["DAYHOFF_OBSERVABILITY_SCHEMA_DIR"])


def _load_schema(name: str) -> dict:
    return json.loads((_schema_root() / name).read_text(encoding="utf-8"))


def _validate(name: str, payload: dict) -> None:
    jsonschema.validate(payload, _load_schema(name))


def test_observability_contract_endpoints_match_shared_frame() -> None:
    with TestClient(app, raise_server_exceptions=False) as client:
        client.get("/healthz")
        client.get("/readyz")
        client.get("/obs_services")

        schema_map = {
            "/healthz": "healthz.schema.json",
            "/readyz": "readyz.schema.json",
        }

        for path, schema_name in schema_map.items():
            response = client.get(path)
            assert response.status_code in {200, 503}, (
                f"{path} returned {response.status_code}"
            )
            payload = response.json()
            _validate(schema_name, payload)
            assert payload["service"] == "bloom"
            assert payload["contract_version"] == "v3"


def test_obs_services_uses_canonical_capability_vocabulary() -> None:
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/obs_services")

    assert response.status_code == 200
    advertised = {
        item["path"]: {"auth": item["auth"], "kind": item["kind"]}
        for item in response.json()["endpoints"]
    }
    assert advertised == {
        "/healthz": {"auth": "none", "kind": "liveness"},
        "/readyz": {"auth": "none", "kind": "readiness"},
        "/health": {"auth": "operator_or_service_token", "kind": "summary"},
        "/obs_services": {"auth": "operator_or_service_token", "kind": "discovery"},
        "/obs_documentation": {
            "auth": "operator_or_service_token",
            "kind": "documentation",
        },
        "/api_health": {"auth": "operator_or_service_token", "kind": "api_rollup"},
        "/endpoint_health": {
            "auth": "operator_or_service_token",
            "kind": "endpoint_rollup",
        },
        "/db_health": {"auth": "operator_or_service_token", "kind": "database"},
        "/api/anomalies": {"auth": "operator_or_service_token", "kind": "anomaly_list"},
        "/api/anomalies/{anomaly_id}": {
            "auth": "operator_or_service_token",
            "kind": "anomaly_detail",
        },
        "/my_health": {"auth": "authenticated_self", "kind": "self"},
        "/auth_health": {"auth": "operator_or_service_token", "kind": "auth"},
        "/api/dag/v2/object/{euid}": {
            "auth": "operator_or_service_token",
            "kind": "dag_exact_lookup",
        },
        "/api/dag/v2/data": {
            "auth": "operator_or_service_token",
            "kind": "dag_native_graph",
        },
        "/api/dag/v2/search": {
            "auth": "operator_or_service_token",
            "kind": "dag_object_search",
        },
    }
    assert "bloom.anomalies_v1" in response.json()["extensions"]
    assert "tapdb.dag_v2" in response.json()["extensions"]
    assert "external_reference_search" in response.json()["capabilities"]
    assert "typed_external_identifier" in response.json()["external_ref_models"]
    assert response.json()["tapdb_dag_contract_version"] == "dag:v2"


def test_obs_services_exposes_dependency_metadata() -> None:
    settings = get_settings()
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/obs_services")

    assert response.status_code == 200
    dependencies = response.json()["dependencies"]
    assert set(dependencies) == {"configured_services", "observed_services"}
    assert isinstance(dependencies["configured_services"], list)
    assert isinstance(dependencies["observed_services"], list)
    if str(settings.atlas.base_url or "").strip():
        assert "atlas" in dependencies["configured_services"]
    assert dependencies["observed_services"] == []


def test_obs_services_does_not_expose_managed_zebra_service() -> None:
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/obs_services")

    assert response.status_code == 200
    managed = response.json()["managed_services"]
    assert managed == []


def test_endpoint_health_uses_route_templates_not_raw_instances() -> None:
    with TestClient(app, raise_server_exceptions=False) as client:
        client.get("/api/anomalies/invalid-identifier")
        response = client.get("/endpoint_health?limit=200")

    assert response.status_code == 200
    route_templates = {item["route_template"] for item in response.json()["items"]}
    assert "/api/anomalies/{anomaly_id}" in route_templates
    assert all("invalid-identifier" not in item for item in route_templates)


def test_base_frame_reports_scm_version() -> None:
    request = SimpleNamespace(
        state=SimpleNamespace(request_id="req-1", correlation_id="corr-1")
    )

    payload = base_frame(request, status="ok")

    assert payload["build"]["version"] == __version__


def test_retired_admin_view_does_not_serve_a_second_dashboard() -> None:
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/admin/observability").status_code == 404


def test_auth_health_exposes_session_summary() -> None:
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/auth_health")

    assert response.status_code == 200
    sessions = response.json()["auth"]["sessions"]
    assert sessions["supported"] is True
    assert sessions["active_session_count"] is None
    assert sessions["recent_user_count"] >= 0
    assert sessions["observed_at"]


def test_db_health_exposes_last_known_schema_drift(monkeypatch) -> None:
    async def _fake_check_database_health():
        return SimpleNamespace(
            status="healthy",
            latency_ms=4.2,
            message="ok",
            details={"observed_at": "2026-03-29T12:00:00+00:00"},
        )

    monkeypatch.setattr(
        "bloom_lims.observability_routes.check_database_health",
        _fake_check_database_health,
    )
    monkeypatch.setattr(
        "bloom_lims.observability.read_schema_drift_report",
        lambda *, target: {
            "status": "drift",
            "checked_at": "2026-03-29T12:01:00+00:00",
            "target": target,
            "tool_version": "3.0.9",
            "summary": "expected=12 live=13",
            "report": {"counts": {"expected": 12, "live": 13}},
            "stderr": "",
        },
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/db_health")

    assert response.status_code == 200
    schema_drift = response.json()["database"]["schema_drift"]
    assert schema_drift["status"] == "drift"
    assert schema_drift["summary"] == "expected=12 live=13"
    assert schema_drift["tool_version"] == "3.0.9"


def test_db_health_returns_payload_when_anomaly_recording_fails(monkeypatch) -> None:
    async def _fake_check_database_health():
        return SimpleNamespace(
            status="unhealthy",
            latency_ms=7.5,
            message="db down",
            details={"observed_at": "2026-03-29T12:02:00+00:00"},
        )

    monkeypatch.setattr(
        "bloom_lims.observability_routes.check_database_health",
        _fake_check_database_health,
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("cannot connect to anomaly store")

    monkeypatch.setattr("bloom_lims.observability_routes._anomaly_repository", _boom)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/db_health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["database"]["status"] == "error"
    assert payload["database"]["latest"]["detail"] == "db down"
    assert payload["database"]["observed_at"]


def test_observability_helpers_cover_empty_rollups_and_db_fallback(monkeypatch) -> None:
    assert _percentile([], 0.95) == 0.0

    rollup = EndpointRollup(method="GET", route_template="/api/v1/health")
    rollup.record(status_code=200, duration_ms=12.5, fingerprint="")
    payload = rollup.to_dict()
    assert payload["fingerprint_count"] == 0
    assert payload["request_count"] == 1

    with TestClient(app, raise_server_exceptions=False) as client:

        async def _fake_check_database_health():
            return SimpleNamespace(
                status="healthy",
                latency_ms=4.2,
                message="ok",
                details={},
            )

        monkeypatch.setattr(
            "bloom_lims.observability_routes.check_database_health",
            _fake_check_database_health,
        )
        monkeypatch.setattr(
            app.state.observability,
            "db_health",
            lambda: (
                ProjectionMetadata(),
                {"status": "ok", "latest": None, "observed_at": None},
            ),
        )

        response = client.get("/db_health")

    assert response.status_code == 200
    assert response.json()["database"]["observed_at"] is None


def test_documentation_is_advertised_with_the_served_release() -> None:
    with TestClient(app) as client:
        routes = client.get("/obs_services").json()["endpoints"]
        route = next(r for r in routes if r["kind"] == "documentation")
        body = client.get(route["path"]).json()
    assert (
        route["contract_version"]
        == body["contract_version"]
        == "dayhoff.documentation.v1"
    )
    assert body["version"] == __version__
    assert body["service"] == "bloom"
    assert body["documents"] and body["glossary"]
