"""A proposed contribution alone cannot establish a physical input."""

from types import SimpleNamespace as Row
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from bloom_lims.domain import pool_policy
from bloom_lims.domain import pooling_queue as queue
from bloom_lims.domain import workflow_evidence as evidence
from bloom_lims.schemas.index_stock import ComposePool, PoolSelection


def test_proposed_amounts_and_actual_observations_stay_independent():
    selection = {
        "platform": "ILMN",
        "name": "requested",
        "destination_tube_euid": "tube",
        "source_well_euids": ["source"],
    }
    proposed = {"value": 1, "unit": "ng", "method": "recorded", "method_revision": "r1"}
    observed = dict(proposed, value=0)
    planned = PoolSelection(**selection, proposed_amounts={"source": proposed})
    command = dict(
        selection,
        operation_key="new",
        operation="record",
        proposal_euid="proposal",
        decision_receipt_euid="decision",
    )
    actual = ComposePool(
        **command,
        proposed_amounts={"source": proposed},
        actual_amounts={"source": observed},
    )
    assert actual.actual_amounts["source"].value == 0
    assert pool_policy.physical_selection(
        planned.model_dump()
    ) == pool_policy.physical_selection(actual.model_dump())
    assert "actual_amounts" not in ComposePool(**command).model_dump()
    assert "proposed_amounts" not in PoolSelection(**selection).model_dump()
    with pytest.raises(ValidationError, match="selected source wells"):
        PoolSelection(**selection, proposed_amounts={"another": proposed})
    with pytest.raises(ValidationError, match="selected source wells"):
        ComposePool(**command, actual_amounts={"another": observed})


@pytest.mark.parametrize(
    "retained", [False, True], ids=["new-member", "retained-member"]
)
def test_one_actual_fill_for_this_signed_bench_item_and_frozen_revision(
    monkeypatch, retained
):
    service = Mock()
    monkeypatch.setattr(
        evidence, "identity", lambda obj: {"euid_spec_version": "1.0.1"}
    )

    def receipt(name, **fields):
        return Row(
            uid=name,
            euid=name,
            tenant_id="tenant",
            record_revision=4,
            json_addl={"properties": {"state": "complete", **fields}},
        )

    item, unrelated = receipt("item"), receipt("other")
    library, pool = receipt("library"), receipt("pool")
    action = {"service": "ekman", "object_kind": "action", "euid": "request"}
    demand = receipt(
        "demand",
        command={
            "method": queue.REQUEST,
            "request": {
                "origin": "plan",
                "request_kind": "resequencing",
                "purpose": "production",
                "workflow_action": action,
            },
        },
    )
    original = {
        "pool_euid": "pool",
        "pool_revision": 2,
        "proposal_euid": "proposal",
        "decision_receipt_euid": "decision",
    }
    member = {
        "library_euid": "library",
        "membership_edge_euid": "edge",
        "actual_amount": None,
    }
    composition = receipt(
        "composition",
        result={**original, "purpose": "production", "contributions": [member]},
    )
    qualified = dict(original)
    qualifying_receipt = composition
    path = {"pool_euid": "pool", "pool_path_edge_euids": ["edge"]}
    members = [{"library_euid": "library", "contributions": [path]}]
    if retained:
        # A second command added B. Its receipt contains no new contribution
        # from A, even though A's original membership is in the frozen scope.
        qualified.update(
            pool_revision=3, proposal_euid="addition", decision_receipt_euid="approval"
        )
        addition = {"library_euid": "second", "membership_edge_euid": "second-edge"}
        qualifying_receipt = receipt(
            "second-composition",
            result={**qualified, "purpose": "production", "contributions": [addition]},
        )
        members.append(
            {
                "library_euid": "second",
                "contributions": [
                    {"pool_euid": "pool", "pool_path_edge_euids": ["second-edge"]}
                ],
            }
        )
    frozen = {
        "members": members,
        "excluded_library_euids": [],
        "pool_qualifications": [qualified],
    }
    scope = receipt(
        "scope",
        result=frozen,
    )
    links = []

    def link(parent, relation, child):
        links.append(
            Row(
                parent_instance_uid=parent.uid,
                parent_instance=parent,
                relationship_type=relation,
                child_instance_uid=child.uid,
                child_instance=child,
            )
        )

    service._lineages_from_parent.side_effect = lambda obj, rel: [
        e
        for e in links
        if e.parent_instance_uid == obj.uid and e.relationship_type == rel
    ]
    service._lineages_to_child.side_effect = lambda obj, rel: [
        e
        for e in links
        if e.child_instance_uid == obj.uid and e.relationship_type == rel
    ]
    link(pool, "planned_scope_pool", scope)
    link(library, "planned_scope_member", scope)
    link(qualifying_receipt, "eligibility_of_frozen_pool", scope)
    if retained:
        link(qualifying_receipt, "contributes_to_pool", pool)
    link(composition, "contributes_to_pool", pool)
    link(library, "library_contribution", composition)
    link(demand, queue.LIBRARY, library)
    link(demand, "pooling_requested_for_bench_item", item)
    link(receipt("proposal"), "admitted_pool_proposal", composition)
    link(receipt("decision"), "authorized_pool_commit", composition)
    assert evidence._pool_contributions(service, item, library, scope) == []
    link(demand, queue.FULFILLED, composition)
    assert evidence._pool_contributions(service, unrelated, library, scope) == []
    (row,) = evidence._pool_contributions(service, item, library, scope)
    assert row["workflow_action"] == action
    assert row["membership_edge_euid"] == "edge"
    assert row["demand"]["object_kind"] == "pooling-demand"
    assert row["composition"]["object_kind"] == "pool-composition"
    assert row["composition"]["revision"] == 4
    assert row["composition"]["euid"] == "composition"
    assert row["pool_revision"] == 2
    assert row["proposal"]["euid"] == "proposal"
    assert row["decision"]["euid"] == "decision"
    assert row["actual_amount"] is None
    frozen["excluded_library_euids"] = ["library"]
    assert evidence._pool_contributions(service, item, library, scope) == []
    frozen["excluded_library_euids"] = []
    for wrong_path in ([], ["second-edge"], ["unrelated", "edge"]):
        path["pool_path_edge_euids"] = wrong_path
        assert evidence._pool_contributions(service, item, library, scope) == []
    path["pool_path_edge_euids"] = ["edge"]
    path["pool_euid"] = "unrelated"
    assert evidence._pool_contributions(service, item, library, scope) == []
    path["pool_euid"] = "pool"
    if retained:
        evidence.properties(composition)["result"]["pool_revision"] = 5
        assert evidence._pool_contributions(service, item, library, scope) == []
        evidence.properties(composition)["result"]["pool_revision"] = 2
    qualified["pool_revision"] += 1
    assert evidence._pool_contributions(service, item, library, scope) == []


def test_observation_exposes_dataset_before_viability(monkeypatch):
    service = Mock()
    run = Row(euid="observed")
    receipt = Row(euid="reconciled", record_revision=2, tenant_id="tenant")
    service._require.side_effect = [run, receipt, Row(euid="scope")]
    service._source.return_value = Row(euid="source")
    item = Row(euid="item", json_addl={"properties": {"platform": "ONT"}})
    registration = {
        "platform": "ONT",
        "observed_run_euid": run.euid,
        "registration_receipt_euid": "registered",
        "owy_state_status": "registered",
        "dataset_revision": "r2",
        "dataset_uri": "dataset",
        "owy_state": {"issuer": "owy", "uri": "pointer", "dataset_revision": "r2"},
    }
    observation = {
        "observed_run_euid": "observed",
        "observed_receipt_euid": "reconciled",
        "observed_key": "observation",
        "scope_key": "scope",
        "scope_receipt_euid": "scope",
        "carrier_euid": "carrier",
        "dataset": "member",
        "owy_state_status": "registered",
    }
    monkeypatch.setattr(evidence, "identity", lambda _: {"euid_spec_version": "1.0.1"})
    monkeypatch.setattr(evidence, "_observed_registration", lambda *_: registration)
    monkeypatch.setattr(evidence, "_current_clock", lambda *_: None)
    monkeypatch.setattr(evidence, "_pool_contributions", lambda *_: [])
    candidate = evidence._candidate(
        service,
        item,
        Row(euid="library", record_revision=3, tenant_id="tenant"),
        Row(euid="prep"),
        observation,
        {},
    )
    assert candidate["registration"] == registration
    assert candidate["library"]["object_kind"] == "library"
    assert candidate["library"]["revision"] == 3
    assert candidate["observed_receipt"]["revision"] == 2
    assert candidate["observed_receipt"]["object_kind"] == "pool-reconciliation"
    assert candidate["viability"]["state"] == "unknown"
    assert candidate["sequenced_at"] is None
