"""Batch evidence remains distinct from intended work, holds and workflow approvals."""

from datetime import datetime
from types import SimpleNamespace as Row
from unittest.mock import Mock

import pytest
from daylily_tapdb.revisions import RevisionConflict
from fastapi import HTTPException
from pydantic import ValidationError

from bloom_lims.api.v1 import labware
from bloom_lims.domain import bench_batches as batches
from bloom_lims.domain import workflow_evidence as evidence
from bloom_lims.schemas.bench import BenchBatch, BenchBatchEvent
from bloom_lims.schemas.labware import ObjectBatch

ACTION = {"operation_key": "roster-key", "operation": "record"}
OBSERVED = {
    **ACTION,
    "item_euid": "member",
    "batch_euid": "batch",
    "observed_identifier": "holder scan",
    "observed_at": "2026-12-16T10:15:00-08:00",
    "reason": "recorded on site",
}


def test_observed_task_is_an_optional_external_identifier():
    service = Mock(operation_id="operation", receipt=Row(euid="observation"))
    batches._observed_task(service, None)
    service.attach_identifier_reference.assert_not_called()
    batches._observed_task(service, "live-task")
    link = service.attach_identifier_reference.call_args.args[0]
    assert (link["source_euid"], link["namespace"], link["kind"], link["value"]) == (
        "observation",
        "ekman",
        "bpmn-task",
        "live-task",
    )
    assert link["relationship_type"] == "observed_bench_task"


def test_roster_and_event_contracts():
    with pytest.raises(ValidationError, match="only once"):
        BenchBatch(**ACTION, stage="quant", station="room", item_euids=["item", "item"])
    assertion = BenchBatchEvent(**OBSERVED, observation="held")
    assert "workflow_task_id" not in assertion.model_dump()
    recorded = BenchBatchEvent(
        **OBSERVED, observation="held", workflow_task_id="live-task"
    )
    assert recorded.model_dump()["workflow_task_id"] == "live-task"
    with pytest.raises(ValidationError):
        BenchBatchEvent(**OBSERVED, observation="held", workflow_task_id=" ")
    assert batches._utc(assertion.observed_at) == "2026-12-16T18:15:00.000000+00:00"
    with pytest.raises(ValidationError):
        BenchBatchEvent(
            **dict(OBSERVED, observed_at=datetime(2026, 12, 16)), observation="held"
        )
    with pytest.raises(ValidationError, match="completion receipt"):
        BenchBatchEvent(**OBSERVED, observation="processed")
    with pytest.raises(ValidationError, match="completion receipt"):
        BenchBatchEvent(**OBSERVED, observation="held", completion_receipt_euid="pick")


@pytest.mark.parametrize("scope", [("tenant", None), (None, "test")])
def test_cross_service_filters_require_complete_identity(scope):
    with pytest.raises(ValueError, match="both"):
        batches._test_members(Mock(), *scope)


def test_cannot_move_correction_to_a_different_member(monkeypatch):
    monkeypatch.setattr(batches, "_receipt", lambda *args: Row(uid=4))
    service = Mock()
    service._lineages_to_child.side_effect = [[Row(parent_instance_uid=1)], []]
    with pytest.raises(ValueError, match="exact member"):
        batches._link_correction(service, Row(uid=1), Row(uid=2), "earlier")
    service._edge.assert_not_called()


def test_processing_requires_that_items_native_completion(monkeypatch):
    service = Mock()
    monkeypatch.setattr(batches, "lock_records", lambda *_: None)
    item = Row(json_addl={"properties": {"state": "completed"}})
    receipt = Row(euid="transfer", json_addl={"properties": {"state": "complete"}})
    link = Row(child_instance=receipt)
    service._lineages_from_parent.return_value = [link]
    with pytest.raises(ValueError, match="this member"):
        batches._completed_operation(service, item, "unrelated", None)
    service._lineages_to_child.return_value = [
        Row(parent_instance=Row(uid=1), parent_instance_uid=1)
    ]
    service._lineages_from_parent.side_effect = [[link], [], [link]]
    with pytest.raises(RevisionConflict, match="already belongs"):
        batches._completed_operation(service, item, "transfer", None)
    assert (
        batches._completed_operation(service, item, "transfer", Row(uid=1)) is receipt
    )


def test_corrected_work_is_preserved_but_does_not_count(monkeypatch):
    service = Mock()
    monkeypatch.setattr(evidence, "identity", lambda _: {"euid_spec_version": "1.0.1"})
    service._scope.return_value = ()
    roster = {
        "stage": "extraction",
        "station": "desk",
        "operator": "creator",
        "recorded_at": "then",
        "members": [{"item_euid": item} for item in ["one", "two", "untouched"]],
    }
    batch = Row(uid=1, euid="roster", json_addl={"properties": {"result": roster}})
    monkeypatch.setattr(batches, "_receipt", lambda *_: batch)

    def event(key, item, observation, previous=None):
        result = dict(
            event_euid=key,
            item_euid=item,
            observation=observation,
            observed_at="2026-12-16T15:00:00.000000+00:00",
            supersedes_event_euid=previous,
        )
        return Row(
            euid=key,
            tenant_id="tenant",
            record_revision=3,
            json_addl={"properties": {"result": result}},
        )

    service.session.scalars.return_value.all.return_value = [
        event("first", "one", "processed"),
        event("other", "two", "processed"),
        event("correction", "one", "held", "first"),
    ]
    result = batches.BenchBatches.batch(service, "roster")
    assert (result["roster_count"], result["processed_count"]) == (3, 1)
    first, second, third = result["members"]
    assert first["history"][0]["corrected_by"] == "correction"
    assert first["history"][1]["observation"] == "held"
    assert [row["status"] for row in result["members"]] == [
        "held",
        "processed",
        "planned",
    ]
    assert first["latest_event_euid"] == "correction"
    assert first["history"][1]["observation_receipt"]["revision"] == 3
    assert not first["processed"] and second["processed"]
    assert not third["processed"] and not third["history"]


def test_one_member_on_hold_after_correction_keeps_five_completions(monkeypatch):
    service = Mock()
    monkeypatch.setattr(evidence, "identity", lambda _: {"euid_spec_version": "2.0.0"})
    ids = ["first", "second", "third", "fourth", "fifth", "sixth"]
    roster = {
        "members": [{"item_euid": item} for item in ids],
        "stage": "extraction",
        "station": "desk",
        "operator": "creator",
        "recorded_at": "then",
    }
    batch = Row(uid=1, euid="roster", json_addl={"properties": {"result": roster}})
    monkeypatch.setattr(batches, "_receipt", lambda *_: batch)

    def event(key, member, state, previous=None):
        result = dict(
            event_euid=key,
            item_euid=member,
            observation=state,
            observed_at="2026-12-16T15:00:00.000000+00:00",
            supersedes_event_euid=previous,
        )
        return Row(
            euid=key,
            tenant_id="tenant",
            record_revision=1,
            json_addl={"properties": {"result": result}},
        )

    rows = [event("record-" + item, item, "processed") for item in ids]
    rows += [
        event("deviation", "sixth", "mismatch", "record-sixth"),
        event("hold", "sixth", "held"),
    ]
    monkeypatch.setattr(batches, "_events", lambda *_: rows)
    result = batches.BenchBatches.batch(service, "roster")
    assert (result["roster_count"], result["processed_count"]) == (6, 5)
    affected = result["members"][-1]
    assert affected["status"] == "held" and not affected["processed"]
    assert affected["history"][0]["corrected_by"] == "deviation"
    assert len(affected["history"]) == 3


def test_bulk_preview_rejects_both_duplicate_keys_without_writing(monkeypatch):
    command = {
        "template_code": "container/tube/generic/2.1",
        **ACTION,
        "name": "sample",
    }
    service = Mock()
    service.preview_object.return_value = {"name": "sample"}
    mutation = Mock()
    monkeypatch.setattr(labware, "create_object", mutation)
    payload = ObjectBatch(
        rows=[command, command, dict(command, operation_key="unique")]
    )
    rows = labware._batch_rows(payload, Mock(), preview_service=service)["rows"]
    assert [r["status"] for r in rows] == ["rejected", "rejected", "preview"]
    service.preview_object.assert_called_once()
    mutation.assert_not_called()


def test_independent_owner_commands_and_partial_recovery(monkeypatch):
    command = {
        "template_code": "container/tube/generic/2.1",
        **ACTION,
        "name": "sample",
    }
    payload = ObjectBatch(
        rows=[dict(command, operation_key=key) for key in ("first", "conflict", "last")]
    )
    result = {
        "object": {"euid": "object"},
        "operation_receipt_euid": "receipt",
        "operation_receipt_euid_spec_version": "1.0.1",
    }
    mutation = Mock(
        side_effect=[
            dict(result, replayed=True),
            HTTPException(409, "conflict"),
            dict(result, replayed=False),
            HTTPException(403, "denied"),
        ]
    )
    monkeypatch.setattr(labware, "create_object", mutation)
    rows = labware.create_objects(payload, Mock())["rows"]
    assert [(r["operation_key"], r["status"]) for r in rows] == [
        ("first", "replayed"),
        ("conflict", "rejected"),
        ("last", "created"),
    ]
    assert rows[1]["code"] == 409
    with pytest.raises(HTTPException) as exc:
        labware.create_objects(payload, Mock())
    assert exc.value.status_code == 403
