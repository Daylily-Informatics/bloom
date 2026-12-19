"""Physical scans are observations. Only the owner identifies issued work."""

from types import SimpleNamespace as Row
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from bloom_lims.api.v1 import labware
from bloom_lims.domain import bench_batches as batches
from bloom_lims.domain import bench_scans as scans
from bloom_lims.domain import workflow_evidence as evidence
from bloom_lims.domain.labware import CONTRACT, LabwareService
from bloom_lims.schemas.bench import BenchBatch, BenchBatchEvent, BenchScan
from bloom_lims.schemas.labware import ObjectBatchPreview, ObjectRequest


def record(name, **props):
    return Row(
        uid=name,
        euid=name,
        record_revision=3,
        tenant_id="tenant",
        json_addl={"properties": props},
    )


def test_one_scan_and_no_implicit_assignment():
    scan = {"namespace": "issuer", "kind": "label", "value": "observed"}
    with pytest.raises(ValidationError, match="issuer-qualified"):
        BenchScan(stage="quant", scanned_identifier=scan, scanned_euid="tube")
    with pytest.raises(ValidationError, match="selected bench item"):
        BenchBatch(
            operation="record",
            operation_key="key",
            stage="quant",
            station="station",
            item_euids=["member"],
            scan_receipts={"unselected": "scan"},
        )


@pytest.mark.parametrize(
    ("matches", "cursor", "status"),
    [
        ([], None, "mismatch"),
        (["one", "two"], None, "ambiguous"),
        (["one"], "next", "ambiguous"),
    ],
)
def test_label_without_unique_source_never_guesses_a_holder(
    monkeypatch, matches, cursor, status
):
    service = Mock(tenant_id=uuid4())
    refs = Mock()
    refs.find_sources.return_value = {
        "items": [{"source": {"euid": item}} for item in matches],
        "page": {"next_cursor": cursor},
    }
    monkeypatch.setattr(scans, "ExternalReferenceService", lambda _: refs)
    payload = BenchScan(
        stage="quant",
        scanned_identifier={
            "namespace": "issuer",
            "kind": "label",
            "value": "observed",
        },
    )
    result = scans.resolve(service, payload.model_dump(), record=True)
    assert result["status"] == status
    assert result["scanned_identifier"]["value"] == "observed"
    assert result["rows"] == []
    assert refs.find_sources.call_args.args[0].tenant_id == service.tenant_id
    service._edge.assert_not_called()
    service.session.scalar.assert_not_called()


def test_rack_preserves_ambiguous_rows_and_moved_holders(monkeypatch):
    service = Mock()
    target = record("rack")
    tube, other = record("tube"), record("other")
    monkeypatch.setattr(scans, "_resolve", lambda *_: (target, "matched"))
    monkeypatch.setattr(
        scans,
        "_holders",
        lambda *_: [
            (other, "elsewhere", {"row": "B", "column": "01"}),
            (tube, "placement", {"row": "A", "column": "01"}),
        ],
    )
    choice = {
        "item_euid": "member",
        "source_material_euid": "portion",
        "placement_lineage_euid": "owns",
    }
    monkeypatch.setattr(
        scans,
        "_work",
        lambda *_: {
            "tube": [choice, dict(choice, item_euid="peer")],
            "other": [
                dict(choice, item_euid="distinct", source_material_euid="other-portion")
            ],
        },
    )
    payload = BenchScan(stage="extraction", scanned_euid="rack").model_dump()
    result = scans.resolve(service, payload)
    assert [row["status"] for row in result["rows"]] == ["ambiguous", "matched"]
    service._edge.assert_not_called()
    snapshot = scans.resolve(service, payload, record=True)
    service._edge.assert_called_once_with(service.receipt, target, scans.TARGET)
    scan = record("scan", result=dict(snapshot, observed_at="then"))
    location = {
        "holder_euid": "tube",
        "placement_lineage_euid": "owns",
        "position_lineage_euid": "placement",
    }
    assert (
        scans.attribution(scan, "member", record("portion"), location)["status"]
        == "ambiguous"
    )
    location["position_lineage_euid"] = "moved"
    assert (
        scans.attribution(scan, "member", record("portion"), location)["status"]
        == "mismatch"
    )


def test_signed_adoption_uses_only_native_links(monkeypatch):
    service = Mock()
    test = {"atlas_test_tenant_id": "tenant", "atlas_test_euid": "ordered-test"}
    signed = dict(
        test,
        atlas_review_tenant_id="reviewer",
        atlas_commercial_signed_review_euid="signed",
    )
    context = record("context", **test, state="adopted", plan_id="plan")
    review = record("review", state="complete", command={"request": signed})
    plan = {
        "service": "ekman",
        "object_kind": "plan",
        "euid": "plan",
        "tenant_id": "plan-tenant",
        "revision": "published",
        "target_euid_spec_version": "1.0.1",
    }
    monkeypatch.setattr(batches.fulfillment, "context_for", lambda *_: context)
    monkeypatch.setattr(batches.fulfillment, "signed_review", lambda *_: review)
    monkeypatch.setattr(batches.fulfillment, "adopted_workflow", lambda *_: plan)
    item = record("item", plan_id="plan")
    binding = batches._binding(service, item)
    assert binding["binding_status"] == "adopted"
    assert binding["workflow_plan"] == plan
    assert binding["signed_review_publication_euid"] == review.euid
    assert (
        batches._binding(service, record("other", plan_id="unrelated"))["workflow_plan"]
        is None
    )
    signed["atlas_test_tenant_id"] = "unrelated"
    result = batches._binding(service, item)
    assert result["binding_status"] == "mismatch"
    assert result["workflow_plan"] is None
    assert result["atlas_test_euid"] is None


@pytest.mark.parametrize("observation", ["mismatch", "ambiguous"])
def test_scan_issue_kept_with_typed_member_and_owner_receipt(monkeypatch, observation):
    service = Mock(email="operator", bench_actor_id="principal")
    service.receipt = record("event")
    service.receipt.created_dt = Row(isoformat=lambda: "2026-12-16T12:00:00+00:00")
    item, batch = record("item", stage="quant"), record("batch")
    service._item.return_value = item
    monkeypatch.setattr(batches, "_receipt", lambda *_: batch)
    monkeypatch.setattr(batches, "_edge", lambda *_: True)
    monkeypatch.setattr(batches, "lock_records", lambda *_: None)
    monkeypatch.setattr(batches.fulfillment, "context_for", lambda *_: None)
    monkeypatch.setattr(batches.fulfillment, "signed_review", lambda *_: None)
    monkeypatch.setattr(evidence, "identity", lambda _: {"euid_spec_version": "1.0.1"})
    command = BenchBatchEvent(
        operation="observe",
        operation_key="key",
        batch_euid="batch",
        item_euid="item",
        observed_identifier="scan",
        reason="recorded",
        observed_at="2026-12-16T10:00:00Z",
        observation=observation,
    )
    result = batches.BenchBatches.record_batch_event(
        service, command.model_dump(mode="json")
    )
    assert result["batch"]["object_kind"] == "bench-batch"
    assert result["bench_item"]["object_kind"] == "bench-item"
    assert result["completion"] is None
    assert result["stage"] == "quant"
    assert result["binding_status"] == "unbound"
    event = record("event", result=result)
    later = record(
        "released",
        result=dict(
            result,
            event_euid="released",
            observation="released",
            observed_at="2026-12-16T11:00:00.000000+00:00",
        ),
    )
    monkeypatch.setattr(batches, "_receipt", lambda *_: event)
    monkeypatch.setattr(batches.fulfillment, "parent", lambda *_: batch)
    service._lineages_from_parent.return_value = [Row(child_instance=item)]
    monkeypatch.setattr(batches, "_events", lambda *_: [later, event])
    row = batches.BenchBatches.batch_event(service, "event")
    assert row["observation_receipt"]["object_kind"] == "bench-observation"
    assert row["observation"] == observation
    assert row["member_status"] == "released"
    assert row["latest_event_euid"] == "released"


def test_calculations_are_preview_only_and_use_persisted_layouts():
    service = Mock()
    template = record("template", labware_contract=CONTRACT)
    template.category = "container"
    template.type = "rack"
    template.json_addl["instantiation_layouts"] = [
        {
            "relationship_type": "contains",
            "child_templates": [
                {
                    "json_addl": {
                        "properties": {"position": {"row": "B", "column": "01"}}
                    }
                },
                {
                    "json_addl": {
                        "properties": {"position": {"row": "C", "column": "02"}}
                    }
                },
            ],
        }
    ]
    service.template.return_value = template
    command = ObjectRequest(
        template_code="container/rack/example/2.1",
        name="draft",
        operation_key="one",
        operation="create",
    )
    preview = LabwareService.preview_object(service, command)
    assert preview["positions"] == 2
    assert preview["addresses"][1]["column"] == "02"
    request = ObjectBatchPreview(
        rows=[command.model_dump(), dict(command.model_dump(), operation_key="two")],
        planned_quantity={"basis": "address", "value": 0.1, "unit": "uL"},
        label_copies=2,
    )
    rows = [
        {"status": "preview", "preview": preview},
        {"status": "preview", "preview": {"positions": 1, "addresses": []}},
    ]
    result = labware._preview_totals(request, rows)
    assert result["objects"] == 1 and result["labels"] == 2
    assert result["planned_total"] == {"value": "0.2", "unit": "uL"}
    assert rows[1]["status"] == "rejected"
    service._make.assert_not_called()
