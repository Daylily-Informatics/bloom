"""A signed hold is evidence in a Test's custody, never an initial pick."""

from types import SimpleNamespace as Row
from unittest.mock import Mock

import pytest
from daylily_tapdb.revisions import RevisionConflict
from fastapi import HTTPException

from bloom_lims.api.v1 import bench
from bloom_lims.domain import bench_fulfillment as fulfillment
from bloom_lims.domain import workflow_evidence as evidence


def test_no_unenrolled_atlas_hold(monkeypatch):
    monkeypatch.setattr(bench, "is_bench_service", lambda *a: False)
    with pytest.raises(HTTPException) as exc:
        bench.held_portion(None, Row())
    assert exc.value.status_code == 403


def test_hold_must_already_belong_to_this_test(monkeypatch):
    monkeypatch.setattr(fulfillment, "find", lambda *_: None)
    with pytest.raises(LookupError, match="existing signed Test"):
        fulfillment.VerifiedBench.held_portion(
            Mock(), {"atlas_test_tenant_id": "tenant", "atlas_test_euid": "other-test"}
        )


@pytest.mark.parametrize("other", [True, False])
def test_other_platform_or_test_does_not_read_named_stock(monkeypatch, other):
    signed = {"command": {"request": {"required_platforms": ["ILMN"]}}}
    item = Row(child_instance=Row())
    monkeypatch.setattr(evidence, "properties", lambda _: signed)
    service = Mock()
    service._lineages_from_parent.return_value = [item] if other else []
    with pytest.raises(LookupError):
        evidence._reserve(service, Row(), "portion", "ONT")
    service._require.assert_not_called()
    service._qc.assert_not_called()


def test_two_holds_are_not_resolved_by_first_match(monkeypatch):
    hold = Row(child_instance=Row(euid="hold"))
    portion = Row(child_instance=Row(euid="portion"))
    monkeypatch.setattr(
        evidence,
        "properties",
        lambda _: {"command": {"request": {"required_platforms": ["ONT"]}}},
    )
    service = Mock()
    service._lineages_from_parent.side_effect = [[hold, hold], [portion], [portion]]
    with pytest.raises(RevisionConflict):
        evidence._reserve(service, Row(), "portion", "ONT")


def test_hold_cannot_become_an_initial_pick(monkeypatch):
    service = Mock()
    service._verified_input.return_value = Row(uid=123), Row()
    monkeypatch.setattr(fulfillment, "claim", lambda *_: (Row(), False))
    service._lineages_from_parent.side_effect = [
        [Row(child_instance=Row())],
        [Row(child_instance_uid=123)],
    ]
    with pytest.raises(RevisionConflict, match="initial pick"):
        fulfillment.VerifiedBench.verified_pick(
            service,
            {
                "atlas_test_tenant_id": "tenant",
                "atlas_test_euid": "test",
                "stage": "quant",
                "atlas_review_tenant_id": "reviewer-tenant",
                "atlas_verification_euid": "verification",
            },
        )
    service._edge.assert_not_called()


@pytest.mark.parametrize(
    ("quantity", "reserved", "state", "available"),
    [
        (0, False, "exhausted", False),
        (1, False, "usable", True),
        (1, True, "usable", False),
        (None, False, "unknown", False),
    ],
)
def test_evidence_keeps_owner_revision_and_reservation(
    monkeypatch, quantity, reserved, state, available
):
    portion = Row(euid="portion", record_revision=4, tenant_id="owner")
    monkeypatch.setattr(evidence, "identity", lambda _: {"euid_spec_version": "1.0.1"})
    monkeypatch.setattr(
        evidence.inventory,
        "measured",
        lambda *_: (
            None
            if quantity is None
            else {"receipt_euid": "amount", "state": "measured", "value": quantity}
        ),
    )
    monkeypatch.setattr(evidence.allocation, "allocation_for", lambda *_: None)
    monkeypatch.setattr(
        evidence.allocation,
        "active_item",
        lambda *_: Row(euid="reservation") if reserved else None,
    )
    s = Mock()
    s._qc.return_value = ("pass", "qc")
    s._lineages_to_child.return_value = [
        Row(parent_instance=Row(euid="holder", bstatus="active"))
    ]
    s._require.side_effect = lambda key: Row(
        euid=key, tenant_id="owner", record_revision=2
    )
    record = evidence._stock_evidence(s, portion)
    assert record["portion"]["revision"] == 4
    assert record["portion"]["object_kind"] == "portion"
    assert record["state"] == state and record["available"] is available
    assert record["qc_receipt"]["revision"] == 2


def test_chronology_is_not_resolved_by_id_order():
    records = [
        {"sequenced_at": value}
        for value in ("2026-12-01T12:00:00-08:00", "2026-12-01T20:00:00Z")
    ]
    result = {"candidates": records, "unresolved": []}
    assert evidence._select(result) == "ambiguous"
    assert "selected" not in result
