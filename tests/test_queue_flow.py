"""Exercise the current bench API, command identity and native claim transitions."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from daylily_tapdb.revisions import RevisionConflict

from bloom_lims.auth.rbac import ENABLE_ATLAS_API_GROUP, Role
from bloom_lims.domain import bench

READ = "/api/v1/labware/bench"
WRITE = "/api/v1/lab-actions/labware/bench"
LOCATION = {
    "holder_euid": "holder-fixture",
    "placement_lineage_euid": "placement-fixture",
    "position_lineage_euid": None,
}
WORK = {
    "operation": "Request",
    "operation_key": "fixture-work",
    "stage": "quant",
    "work_key": "work-fixture",
    "origin": "plan",
    "source_material_euid": "source-fixture",
}
ITEM = {
    "operation_key": "fixture-command",
    "operation": "Command",
    "item_euid": "item-fixture",
}


def test_queue_filters_are_applied_at_the_current_tenant(
    bloom_client, sign_in, storage, monkeypatch
):
    user = sign_in(Role.READ_ONLY)
    lookup = Mock(return_value={"items": []})
    monkeypatch.setattr(bench.BenchService, "items", lookup)
    params = {
        "stage": "quant",
        "platform": "ONT",
        "state": "ready",
        "origin": "plan",
        "limit": 5,
        "cursor": "cursor",
    }
    result = bloom_client.get(f"{READ}/items", params=params)
    assert result.status_code == 200
    assert storage.call_args.kwargs["tenant_id"] == user.tenant_id
    lookup.assert_called_once_with(**params)


def test_plan_work_requires_the_specific_integration(
    bloom_client, sign_in, monkeypatch, storage
):
    user = sign_in(token=True, groups=[ENABLE_ATLAS_API_GROUP])
    monkeypatch.setenv("BLOOM_BENCH_PLAN_PRINCIPAL_EUID", str(uuid4()))
    assert bloom_client.post(f"{WRITE}/items", json=WORK).status_code == 403
    storage.assert_not_called()
    monkeypatch.setenv("BLOOM_BENCH_PLAN_PRINCIPAL_EUID", user.user_id)
    enqueue = Mock(return_value={"item": {"state": "ready"}})
    monkeypatch.setattr(bench.BenchService, "execute", enqueue)
    response = bloom_client.post(f"{WRITE}/items", json=WORK)
    assert response.status_code == 200
    assert enqueue.call_args.args[0] == "enqueue_bench"
    assert enqueue.call_args.args[1]["work_key"] == WORK["work_key"]


@pytest.mark.parametrize(
    "fields",
    [
        {"origin": "atlas_receiving"},
        {"origin": "research", "atlas_test_euid": "fixture"},
        {"origin": "deviation", "plan_id": "plan-fixture"},
    ],
)
def test_manual_work_cannot_claim_a_plan_or_receiving_handoff(
    bloom_client, sign_in, storage, fields
):
    sign_in()
    assert bloom_client.post(f"{WRITE}/items", json=WORK | fields).status_code == 400
    storage.assert_not_called()


@pytest.mark.parametrize(
    ("route", "method", "fields"),
    [
        ("claims", "claim_bench", {"expected_location": LOCATION}),
        (
            "releases",
            "release_bench",
            {"reason": "release fixture", "claim_euid": "claim"},
        ),
        ("completions", "complete_bench", {"bench_operation_key": "bench-operation"}),
    ],
)
def test_current_commands_retain_item_actor_and_operation_key(
    bloom_client, sign_in, storage, monkeypatch, route, method, fields
):
    user = sign_in()

    def execute(self, name, data, **kwargs):
        assert self.bench_actor_id == user.user_id
        assert name == method
        if method in {"claim_bench", "release_bench"}:
            assert data["principal"] == user.user_id
        assert data["item_euid"] == ITEM["item_euid"]
        for field, value in fields.items():
            assert data[field] == value
        assert kwargs == {
            "operation_key": ITEM["operation_key"],
            "operation": ITEM["operation"],
            "workset_euid": None,
        }
        return {"item": data}

    monkeypatch.setattr(bench.BenchService, "execute", execute)
    assert bloom_client.post(f"{WRITE}/{route}", json=ITEM | fields).status_code == 200


@pytest.mark.parametrize("route", ["quant-starts", "extraction-starts"])
def test_service_cannot_sign_a_bench_decision(bloom_client, sign_in, storage, route):
    sign_in(token=True)
    assert bloom_client.post(f"{WRITE}/{route}", json=ITEM).status_code == 403
    storage.assert_not_called()


def test_claim_conflict_release_and_reclaim(monkeypatch):
    """Leave the business transitions intact, isolating record access and row locks."""
    service = bench.BenchService(
        Mock(),
        tenant_id=uuid4(),
        email="staff@staff.example.invalid",
        domain_code="Z",
        owner_repo_name="bloom",
    )
    service.bench_actor_id = "staff-fixture"
    item = SimpleNamespace(
        uid=uuid4(), json_addl={"properties": {"state": "ready", "stage": "quant"}}
    )
    source = SimpleNamespace(uid=uuid4())
    current = LOCATION.copy()
    monkeypatch.setattr(service, "_item", lambda key: item)
    monkeypatch.setattr(service, "_lineages_to_child", lambda *_: [])
    monkeypatch.setattr(service, "_source", lambda row: source)
    monkeypatch.setattr(service, "_holder", lambda key: object())
    monkeypatch.setattr(service, "_location", lambda row: current)
    monkeypatch.setattr(service, "_row", lambda row: bench.properties(row).copy())
    monkeypatch.setattr(bench, "lock_records", Mock())
    monkeypatch.setattr(bench.fulfillment, "context_for", lambda *args: None)
    monkeypatch.setattr(bench.fulfillment, "group_for", lambda *args: None)
    monkeypatch.setattr(bench.allocation, "assign", Mock())
    monkeypatch.setattr(bench.allocation, "free", Mock())
    monkeypatch.setattr(bench.allocation, "allocation_for", Mock())
    edge = SimpleNamespace(child_instance_uid=item.uid, euid="claim")
    monkeypatch.setattr(bench.allocation, "active_item", lambda *args: edge)
    monkeypatch.setattr(
        bench.allocation,
        "update_state",
        lambda service, row, **values: bench.properties(row).update(values),
    )
    request = ITEM | {"expected_location": LOCATION.copy()}
    assert service.claim_bench(request)["item"]["state"] == "claimed"
    with pytest.raises(RevisionConflict, match="ready"):
        service.claim_bench(request)
    service.bench_actor_id = "another-operator"
    with pytest.raises(PermissionError):
        service.release_bench(
            ITEM | {"reason": "other operator", "claim_euid": "claim"}
        )
    service.bench_actor_id = "staff-fixture"
    current["holder_euid"] = "other-holder"
    with pytest.raises(RevisionConflict, match="location changed"):
        service._held(item)
    release = ITEM | {"reason": "moved", "claim_euid": "claim"}
    assert service.release_bench(release)["item"]["state"] == "ready"
    with pytest.raises(RevisionConflict, match="source moved"):
        service.claim_bench(request)
    request["expected_location"] = current
    assert service.claim_bench(request)["item"]["claimed_location"] == current
    edge.euid = "later-claim"
    with pytest.raises(RevisionConflict, match="claim changed"):
        service.release_bench(release)
