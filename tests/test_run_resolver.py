"""Run identity belongs to the observed dataset and its authorized OWY registrar."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bloom_lims.domain import observed_runs
from bloom_lims.domain.observed_runs import ObservedRunService

ROUTE = "/api/v1/lab-actions/labware/observed-runs"
DATASET = {
    "operation_key": "fixture-registration",
    "operation": "Record observed dataset",
    "name": "fixture",
    "platform": "ILMN",
    "source_system": "fixture-source",
    "run_type": "fixture",
    "physical_run_key": "fixture-event",
    "storage_uri": "s3://example.invalid/dataset/",
    "dataset_revision": "r1",
    "source_fingerprint": {"run": "fixture"},
    "instrument": None,
    "flowcells": [],
    "pool_material_euid": None,
}
STATE = {
    "issuer": "owy",
    "uri": "s3://example.invalid/dataset/state.json",
    "dataset_revision": "r1",
}
OWY = "offwithyou-seqnas-xfer"


@pytest.mark.parametrize(
    "platform,identifier,run_type",
    [
        ("ILMN", "TESTING-ILMN", "ILLUMINA"),
        ("ILMN", "TESTING-ILMN", "ilmn"),
        ("ONT", "TESTING-ONT", "ONT"),
        ("ONT", "TESTING-ILMN", "ont"),
        ("ULTIMA", "TESTING-ULTIMA", "ULTIMA"),
        ("ILMN", "TESTING-ULTIMA", "illumina"),
    ],
)
def test_owy_rejects_an_unreadable_run_before_claiming_its_key(
    platform, identifier, run_type
):
    service = Mock()
    service._observed_object.return_value.json_addl = {
        "properties": {"identifier_source": OWY, "observed_identifier": identifier}
    }
    request = dict(
        DATASET,
        platform=platform,
        source_system=OWY,
        run_type=run_type,
        instrument={
            "euid": None,
            "identifier": identifier,
            "name": identifier,
            "source_system": OWY,
        },
    )
    with pytest.raises(ValueError, match="run_type"):
        ObservedRunService.register_observed_run(service, request)
    service.factory.claim_instance_by_identity.assert_not_called()


@pytest.mark.parametrize(
    "source,platform,identifier,run_type",
    [
        (OWY, "ILMN", "TESTING-ILMN", "illumina"),
        (OWY, "ONT", "TESTING-ONT", "ont"),
        (OWY, "ULTIMA", "TESTING-ULTIMA", "ultima"),
        (OWY, "ILMN", "other-instrument", "existing-observation"),
        ("archive", "ILMN", "TESTING-ILMN", "historical-provider-evidence"),
    ],
)
def test_existing_run_and_sequencer_are_reused_without_rewriting_run_type(
    monkeypatch, source, platform, identifier, run_type
):
    service = Mock(workset=None)
    service._lineages_to_child.return_value = []
    instrument = service._observed_object.return_value
    instrument.json_addl = {
        "properties": {"identifier_source": source, "observed_identifier": identifier}
    }
    run = SimpleNamespace(
        is_deleted=False, json_addl={"properties": {"run_type": run_type}}
    )
    claim = service.factory.claim_instance_by_identity
    claim.return_value = SimpleNamespace(
        instance=run, outcome=observed_runs.IdentityClaimOutcome.EXISTING
    )
    monkeypatch.setattr(observed_runs, "lock_records", Mock())
    monkeypatch.setattr(observed_runs, "object_payload", lambda obj, kind: obj)
    request = dict(
        DATASET,
        platform=platform,
        source_system=source,
        run_type=run_type,
        instrument={"euid": "existing-instrument"},
        references=[],
    )
    result = ObservedRunService.register_observed_run(service, request)
    assert result["run"] is run
    assert result["instrument"] is instrument
    assert claim.call_args.kwargs["properties"]["run_type"] == run_type
    service._make.assert_not_called()


@pytest.mark.parametrize("platform", ["ILMN", "ONT", "ULTIMA"])
def test_run_keeps_the_selected_dataset_and_command(
    bloom_client, sign_in, storage, monkeypatch, platform
):
    sign_in()
    execute = Mock(return_value={"replayed": False})
    monkeypatch.setattr(ObservedRunService, "execute", execute)
    result = bloom_client.post(ROUTE, json=DATASET | {"platform": platform})
    assert result.status_code == 200
    name, data = execute.call_args.args
    assert name == "register_observed_run"
    assert data["platform"] == platform
    assert data["dataset_revision"] == "r1"
    assert "owy_state" not in data
    assert execute.call_args.kwargs["operation_key"] == DATASET["operation_key"]


@pytest.mark.parametrize(
    "instrument",
    [
        {},
        {"identifier": "unqualified"},
        {"euid": "existing-fixture", "identifier": "unrelated"},
    ],
)
def test_rejects_ambiguous_or_partial_run_identity(
    bloom_client, sign_in, storage, instrument
):
    sign_in()
    assert (
        bloom_client.post(ROUTE, json=DATASET | {"instrument": instrument}).status_code
        == 422
    )
    storage.assert_not_called()


def test_registrar_is_bound_to_one_principal(
    bloom_client, sign_in, storage, monkeypatch
):
    registrar = sign_in(token=True)
    monkeypatch.setenv("BLOOM_OWY_REGISTRAR_EUID", "other-registrar")
    body = DATASET | {"owy_state": STATE}
    assert bloom_client.post(ROUTE, json=body).status_code == 403
    storage.assert_not_called()
    monkeypatch.setenv("BLOOM_OWY_REGISTRAR_EUID", registrar.user_id)
    execute = Mock(return_value={"replayed": True})
    monkeypatch.setattr(ObservedRunService, "execute", execute)
    result = bloom_client.post(ROUTE, json=body)
    assert result.status_code == 200
    assert result.json()["replayed"] is True
    assert execute.call_args.args[1]["owy_state"] == STATE


@pytest.mark.parametrize(
    "change",
    [
        {"dataset_revision": "other"},
        {"uri": "s3://example.invalid/folder/"},
        {"uri": "https://example.invalid/file"},
        {"uri": STATE["uri"] + "?version=2"},
    ],
)
def test_invalid_state_never_reaches_storage(
    bloom_client, sign_in, storage, monkeypatch, change
):
    registrar = sign_in(token=True)
    monkeypatch.setenv("BLOOM_OWY_REGISTRAR_EUID", registrar.user_id)
    assert (
        bloom_client.post(
            ROUTE, json=DATASET | {"owy_state": STATE | change}
        ).status_code
        == 400
    )
    storage.assert_not_called()
