"""Cover the maintained native revision guard and Bloom HTTP contract."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields
from fastapi.testclient import TestClient

from bloom_lims.app import create_app
from bloom_lims.domain import labware


def test_refresh_never_applies_a_stale_proposal():
    session = Mock()
    row = SimpleNamespace(record_revision=3, name="saved")
    with pytest.raises(RevisionConflict):
        apply_guarded_fields(session, row, {"name": "stale"}, expected_revision=2)
    assert row.name == "saved"
    session.flush.assert_not_called()
    apply_guarded_fields(session, row, {"name": "changed"}, expected_revision=3)
    assert row.name == "changed"
    session.flush.assert_called_once()
    session.refresh.assert_called_once_with(row)


def test_native_conflict_returns_409_without_leaking_into_the_next_request():
    app = create_app()

    @app.get("/revision-contract")
    def guarded_change(revision: int):
        apply_guarded_fields(
            Mock(),
            SimpleNamespace(record_revision=3),
            {"name": "change"},
            expected_revision=revision,
        )
        return {"ok": True}

    with TestClient(app, base_url="https://localhost:8912") as client:
        stale = client.get("/revision-contract?revision=2")
        assert stale.status_code == 409
        assert stale.json()["code"] == "stale_revision"
        assert client.get("/revision-contract?revision=3").json() == {"ok": True}


@pytest.mark.parametrize(
    "key",
    [
        "measurement",
        "measurement.outcome",
        "transfer_qc_assay",
        "physical_run_key",
        "source_fingerprint",
        "registration_contract",
    ],
)
@pytest.mark.parametrize("clear", [True, False])
def test_generic_editor_cannot_change_owner_evidence(monkeypatch, key, clear):
    obj = SimpleNamespace(category="data", type="qc")
    service = SimpleNamespace(session=Mock(), _require=lambda _: obj)
    monkeypatch.setattr(labware, "lock_records", lambda *_: None)
    monkeypatch.setattr(
        labware, "properties", lambda _: {"registration_contract": "observed"}
    )
    monkeypatch.setattr(labware, "identity", lambda _: {"template_code": "fixture"})
    command = {"clear_paths": [key]} if clear else {"properties": {key: None}}
    with pytest.raises(ValueError, match="immutable"):
        labware.LabwareService.edit_properties(
            service, {"euid": "test-object", **command}
        )


def test_two_users_share_only_the_engine(monkeypatch):
    from uuid import uuid4

    from daylily_tapdb.security_context import Attribution, TapdbTransactionContext
    from sqlalchemy import create_engine

    from bloom_lims import native_runtime as runtime

    tenant = uuid4()
    cfg = {
        "config_path": "/test/bloom",
        "domain_code": "lab",
        "owner_repo_name": "bloom",
        "tenant_id": str(tenant),
        "additional_tenant_ids": [],
    }
    context = TapdbTransactionContext(
        config_identity=cfg["config_path"],
        schema_name="lab",
        domain_code="lab",
        owner_repo_name="bloom",
        tenant_id=str(tenant),
        additional_tenant_ids=(),
        actor="bloom",
        attribution=None,
    )
    connection = Mock(config_identity=cfg["config_path"])
    connection.transaction_context.return_value = context
    engine = create_engine("sqlite://")
    connection.engine.execution_options.return_value = engine
    open_pool = Mock(return_value=connection)
    install = Mock()
    monkeypatch.setattr(runtime, "_pool", None)
    monkeypatch.setattr(runtime, "_open_connection", open_pool)
    monkeypatch.setattr(runtime, "get_tapdb_db_config", lambda: cfg)
    monkeypatch.setattr(runtime, "apply_transaction_context", install)
    users = [
        Attribution("human", "fixture", name, "bloom", str(uuid4()), str(uuid4()))
        for name in ("first", "second")
    ]
    try:
        for actor in users:
            with runtime.database_session(actor=actor, tenant_id=tenant) as session:
                session.connection()
                session.commit()
                session.connection()
        assert [call.args[1].attribution for call in install.call_args_list] == [
            users[0],
            users[0],
            users[1],
            users[1],
        ]
        assert all(
            call.args[1].actor == call.args[1].attribution.actor_subject
            and call.kwargs["assert_runtime_role"]
            for call in install.call_args_list
        )
        open_pool.assert_called_once()
        connection.close.assert_not_called()
        with pytest.raises(PermissionError):
            with runtime.database_session(actor=users[0], tenant_id=uuid4()):
                pytest.fail("Unassigned tenant opened a session")
    finally:
        runtime.close_records_pool()
        engine.dispose()
    connection.close.assert_called_once()
