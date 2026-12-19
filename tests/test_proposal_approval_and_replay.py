"""Exercise grant selection and Atlas reference identity without service calls."""

import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from bloom_lims.domain import atlas_verification_reference as references
from bloom_lims.domain import pool_policy
from bloom_lims.domain.reference_replay import ReferenceReplayService

SCOPE = pool_policy.LAB_POOL_RULE_SCOPE
PIN = {"rule_key": "fixture", "release": "1.0.0", "profile_revision": "1"}


def proof(name):
    return {
        "target_euid": name,
        "target_tenant_id": None,
        "object_kind": "file",
        "revision": "1",
    }


def test_later_individual_grant_cannot_replace_a_recorded_approval(
    tmp_path, monkeypatch
):
    tenant = uuid4()
    draft = {"policy_scope": SCOPE, "rule_pin": PIN, "proposal_digest": "draft"}
    scope_grant = {"rule_pin": PIN, "approval_evidence": proof("whole")}
    individual = {"rule_pin": PIN, "approval_evidence": proof("individual")}
    monkeypatch.setenv(
        "BLOOM_POOL_RULE_POLICIES_JSON", json.dumps({"policies": {SCOPE: scope_grant}})
    )
    monkeypatch.delenv("BLOOM_POOL_PROPOSAL_APPROVALS_FILE", raising=False)
    recorded = {**draft, "approval_evidence": scope_grant["approval_evidence"]}
    assert pool_policy.proposal_approval(recorded, tenant) == scope_grant

    approvals = tmp_path / "grants.json"
    approvals.write_text(json.dumps({str(tenant): {"draft": individual}}))
    monkeypatch.setenv("BLOOM_POOL_PROPOSAL_APPROVALS_FILE", str(approvals))
    assert pool_policy.proposal_approval(recorded, tenant) == scope_grant
    assert pool_policy.proposal_approval(draft, tenant) == {
        **individual,
        "proposal_digest": "draft",
    }
    assert pool_policy.proposal_approval(draft, uuid4()) == scope_grant

    withdrawn = {"rule_pin": PIN, "approval_evidence": None}
    monkeypatch.setenv(
        "BLOOM_POOL_RULE_POLICIES_JSON", json.dumps({"policies": {SCOPE: withdrawn}})
    )
    assert pool_policy.proposal_approval(recorded, tenant) is None
    assert pool_policy.proposal_approval(draft, tenant)["approval_evidence"] == proof(
        "individual"
    )


@pytest.mark.parametrize("commercial", [False, True])
def test_replay_rejects_inconsistent_test_kind_before_writing(monkeypatch, commercial):
    service = Mock(tenant_id=uuid4())
    member = {
        "library_euid": "library",
        "lineage_issues": [],
        "specimens": [{"specimen_holder_euid": "tube", "specimen_euid": "material"}],
    }
    intent = {
        "state": "complete",
        "command": {"method": "record_pool_scope"},
        "result": {"members": [member]},
    }
    service._require.side_effect = [
        SimpleNamespace(json_addl={"properties": intent}),
        SimpleNamespace(
            type="library",
            euid="library",
            json_addl={"properties": {"operational_use": "TESTING"}},
        ),
        SimpleNamespace(euid="tube"),
        SimpleNamespace(euid="material"),
    ]
    target = Mock()
    monkeypatch.setattr(references, "_target", target)
    store = Mock()
    monkeypatch.setattr(references, "ExternalReferenceService", store)
    stored = {
        "target_service_id": "atlas",
        "target_object_euid": "subject-test",
        "target_tenant_id": str(service.tenant_id),
        "target_object_kind": "test",
    }
    store.return_value.resolve.return_value = SimpleNamespace(
        json_addl={"properties": stored}
    )
    request = {
        "intent_receipt_euid": "intent",
        "library_euid": "library",
        "source_tube_euid": "tube",
        "source_material_euid": "material",
        "sources": [{"run_identifier": "archived"}],
        "files": [
            {
                "artifact": {
                    "target_tenant_id": None,
                    "object_kind": "file",
                    "target_euid": "file",
                },
                "run_identifiers": ["archived"],
                "use": "analysis_input",
            }
        ],
        "file_manifest": {"target_euid": "manifest"},
        "mapping": {"target_euid": "mapping"},
        "atlas_test_euid": "subject-test",
    }
    if commercial:
        request["commercial_bench_item_euid"] = "bench"
    with pytest.raises(ValueError, match="expected order_test, found test"):
        ReferenceReplayService.record_reference_replay_input(service, request)
    target.assert_called_once_with(service, "subject-test", references.ORDER_TEST_KIND)
    service._dewey_evidence.assert_not_called()
    service.attach_identifier_reference.assert_not_called()
    service.attach_reference.assert_not_called()
