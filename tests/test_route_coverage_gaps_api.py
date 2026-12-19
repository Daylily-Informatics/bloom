"""Run current labware actions through the public API and native session boundary."""

from unittest.mock import Mock

import pytest
from daylily_tapdb.revisions import RevisionConflict

from bloom_lims.api.v1 import printing
from bloom_lims.auth.rbac import Role
from bloom_lims.domain.labware import LabwareService
from bloom_lims.integrations.printing import AcceptOnlyPrintProvider

CREATE = "/api/v1/lab-actions/labware/objects"
PAYLOAD = {
    "operation_key": "fixture-create",
    "operation": "Create object",
    "name": "fixture",
    "template_code": "container/tube/fixture/1.0",
}


def test_object_action_keeps_the_command_and_native_identity(
    bloom_client, sign_in, storage, monkeypatch
):
    principal = sign_in()
    execute = Mock(return_value={"replayed": False})
    monkeypatch.setattr(LabwareService, "execute", execute)
    response = bloom_client.post(CREATE, json=PAYLOAD)
    assert response.status_code == 200
    assert response.json() == {"replayed": False}
    assert storage.call_args.kwargs["tenant_id"] == principal.tenant_id
    actor = storage.call_args.kwargs["actor"]
    assert actor.actor_subject == principal.actor_subject
    assert actor.operation_id == PAYLOAD["operation_key"]
    execute.assert_called_once_with(
        "create_object",
        {
            "name": "fixture",
            "template_code": PAYLOAD["template_code"],
            "properties": {},
        },
        operation=PAYLOAD["operation"],
        operation_key=PAYLOAD["operation_key"],
        workset_euid=None,
    )


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (LookupError, 404),
        (ValueError, 400),
        (PermissionError, 403),
        (RevisionConflict, 409),
    ],
)
def test_native_failures_keep_their_http_disposition(
    bloom_client, sign_in, storage, monkeypatch, error, status
):
    sign_in()
    monkeypatch.setattr(LabwareService, "execute", Mock(side_effect=error("conflict")))
    response = bloom_client.post(CREATE, json=PAYLOAD)
    assert response.status_code == status


@pytest.mark.parametrize(
    "invalid",
    [
        {"template_code": "missing"},
        {"operation_key": ""},
        {"operation_key": "a" * 451},
        {"name": ""},
        {"uuid": "client-side-id"},
    ],
)
def test_invalid_commands_stop_before_storage(bloom_client, sign_in, storage, invalid):
    sign_in()
    assert bloom_client.post(CREATE, json=PAYLOAD | invalid).status_code == 422
    storage.assert_not_called()


def test_read_only_user_cannot_write(bloom_client, sign_in, storage):
    sign_in(Role.READ_ONLY)
    assert bloom_client.post(CREATE, json=PAYLOAD).status_code == 403
    storage.assert_not_called()


SCAN_CHANGE = "/api/v1/lab-actions/labware/tube-scans/change-link"
SCAN_PAYLOAD = {
    "operation_key": "fixture-change-link",
    "operation": "Change tube scan association",
    "source_euid": "source-fixture",
    "source_lineage_euid": "lineage-fixture",
    "artifact_euid": "artifact-fixture",
    "artifact_tenant_id": None,
    "artifact_euid_spec_version": "fixture-version",
}


@pytest.mark.parametrize("destination", [None, "destination-fixture"])
def test_scan_change_passes_exact_link_and_actor(
    bloom_client, sign_in, storage, monkeypatch, destination
):
    principal = sign_in()
    execute = Mock(return_value={"replayed": False})
    monkeypatch.setattr(LabwareService, "execute", execute)
    change = SCAN_PAYLOAD | {"destination_euid": destination}
    result = bloom_client.post(SCAN_CHANGE, json=change)
    assert result.status_code == 200
    assert storage.call_args.kwargs["tenant_id"] == principal.tenant_id
    assert storage.call_args.kwargs["actor"].actor_subject == principal.actor_subject
    operation = change.pop("operation")
    key = change.pop("operation_key")
    execute.assert_called_once_with(
        "change_tube_scan",
        change,
        operation=operation,
        operation_key=key,
        workset_euid=None,
    )


def test_scan_change_requires_write_access(bloom_client, sign_in, storage):
    sign_in(Role.READ_ONLY)
    assert bloom_client.post(SCAN_CHANGE, json=SCAN_PAYLOAD).status_code == 403
    storage.assert_not_called()


@pytest.mark.parametrize(
    ("path", "method", "key"),
    [
        ("objects/source-fixture", "object", "source-fixture"),
        ("operations/request/fixture", "operation_receipt", "request/fixture"),
        ("tubes/tube-fixture/identity", "tube_identity", "tube-fixture"),
        ("material-placements/source-fixture", "material_placement", "source-fixture"),
        (
            "materials/source-fixture/provenance",
            "material_provenance",
            "source-fixture",
        ),
    ],
)
def test_native_reads_keep_the_requested_identity(
    bloom_client, sign_in, storage, monkeypatch, path, method, key
):
    sign_in(Role.READ_ONLY)
    lookup = Mock(return_value={"name": "fixture"})
    monkeypatch.setattr(LabwareService, method, lookup)
    result = bloom_client.get("/api/v1/labware/" + path)
    assert result.status_code == 200
    assert result.json()["name"] == "fixture"
    lookup.assert_called_once_with(key)


def test_printing_uses_the_selected_provider_and_does_not_queue(
    bloom_client, sign_in, storage, monkeypatch
):
    sign_in()
    lookup = Mock(return_value={"name": "fixture"})
    monkeypatch.setattr(LabwareService, "object", lookup)
    monkeypatch.setattr(printing, "get_print_provider", AcceptOnlyPrintProvider)
    response = bloom_client.post(
        "/api/v1/printing/jobs", json={"euid": "label-fixture"}
    )
    assert response.status_code == 200
    lookup.assert_called_once_with("label-fixture")
    assert response.json()["dispatched"] is False
    assert response.json()["queued"] is False
