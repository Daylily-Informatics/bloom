"""Exercise authoritative queue decisions with isolated native storage boundaries."""

from concurrent.futures import ThreadPoolExecutor
from copy import copy
from datetime import datetime, timezone
from threading import Barrier, Lock
from types import SimpleNamespace as Record
from unittest.mock import Mock
from uuid import uuid4

import pytest
from daylily_tapdb.revisions import RevisionConflict
from pydantic import ValidationError

from bloom_lims.auth.rbac import Role
from bloom_lims.domain import bench, labware
from bloom_lims.domain import bench_batches as batches
from bloom_lims.domain import bench_queues as queues
from bloom_lims.schemas.bench import BenchBatch, QueueDefinition, QueueSelection

READ = "/api/v1/labware/bench"
WRITE = "/api/v1/lab-actions/labware/bench"
ACTION = {"operation_key": "choose", "operation": "Select bench queue"}
SELECT = {
    "item_euid": "item",
    "queue_euid": "west",
    "action": "select",
    "expected_event_euid": None,
    "reason": "Proposed roster",
}
BINDING = {
    "binding_status": "adopted",
    "atlas_test_tenant_id": "buyer",
    "atlas_test_euid": "test",
    "signed_review_publication_euid": "review",
    "workflow_plan": {"euid": "plan"},
}


def record(name, **props):
    return Record(
        euid=name,
        uid=name,
        record_revision=1,
        euid_spec_version="2.0.0",
        created_dt=datetime.now(timezone.utc),
        json_addl={"properties": props},
    )


def test_explicit_precondition_and_typed_selectors():
    with pytest.raises(ValidationError):
        QueueSelection(
            **ACTION, **{k: v for k, v in SELECT.items() if k != "expected_event_euid"}
        )
    with pytest.raises(ValidationError):
        QueueSelection(**ACTION, **(SELECT | {"action": "withdraw"}))
    with pytest.raises(ValidationError):
        QueueDefinition(**ACTION, name="Filtered", stage="extraction", platform="ONT")
    with pytest.raises(ValidationError):
        BenchBatch(
            **ACTION,
            station="desk",
            stage="quant",
            item_euids=["item"],
            expected_assignments={"another": "other"},
        )
    assert not queues._matches(
        {"stage": "quant", "origin": "plan", "platform": None, "qc_state": None},
        {"stage": "quant", "origin": "research"},
    )


@pytest.fixture
def owner(monkeypatch):
    service = bench.BenchService(
        Mock(),
        tenant_id=uuid4(),
        email="operator@example.test",
        domain_code="fixture",
        owner_repo_name="bloom",
    )
    service.bench_actor_id = "staff"
    service.item_record = item = record("item", state="ready", stage="extraction")
    service.facts = {
        "stage": "extraction",
        "origin": "research",
        "platform": None,
        "state": "ready",
        "source_location": {
            "holder_euid": "tube",
            "placement_lineage_euid": "at",
            "position_lineage_euid": None,
        },
        "source_material_euid": "source",
        "reservation": None,
        "qc_state": "unseen",
        "qc_decision_euid": None,
        "signed_review_publication_euid": None,
        "selection_revision": None,
        "fulfillment_source_role": None,
    }
    service.edges = []
    service.catalog = {}
    service.receipts = {}

    def link(parent, child, kind):
        edge = record(kind, labware={"state": "active"})
        edge.parent_instance, edge.child_instance = parent, child
        service.edges.append(edge)
        return edge

    def claim(session, *, identity_key, properties, **kwargs):
        if identity_key in service.receipts:
            return Record(
                instance=service.receipts[identity_key],
                outcome=labware.IdentityClaimOutcome.EXISTING,
            )
        receipt = record(properties["operation_id"], **properties)
        service.receipts[identity_key] = receipt
        return Record(instance=receipt, outcome="created")

    def apply(session, obj, changes, **kwargs):
        obj.json_addl = changes["json_addl"]
        obj.record_revision += 1

    monkeypatch.setattr(service, "factory", Record(claim_instance_by_identity=claim))
    monkeypatch.setattr(labware, "apply_guarded_fields", apply)
    monkeypatch.setattr(queues.allocation, "apply_guarded_fields", apply)
    for module in (queues, batches, labware):
        monkeypatch.setattr(module, "lock_records", Mock())
    monkeypatch.setattr(service, "_item", lambda key: item)
    monkeypatch.setattr(service, "_source", lambda target: record("source"))
    monkeypatch.setattr(service, "_row", lambda target: service.facts.copy())
    monkeypatch.setattr(service, "_edge", link)
    monkeypatch.setattr(
        service,
        "_lineages_to_child",
        lambda obj, rel: [
            edge
            for edge in service.edges
            if edge.euid == rel and edge.child_instance is obj
        ],
    )
    monkeypatch.setattr(
        batches, "_receipt", lambda svc, key, method: service.catalog[key]
    )
    monkeypatch.setattr(
        batches, "_binding", lambda *args, **kw: {"binding_status": "unbound"}
    )
    monkeypatch.setattr(
        queues, "bloom_reference", lambda obj, kind, rev: {"euid": obj.euid}
    )
    monkeypatch.setattr(
        service,
        "queue_definitions",
        lambda stage: [
            queues._result(receipt)
            for receipt in service.catalog.values()
            if not service._lineages_to_child(receipt, queues.RETIRED)
        ],
    )
    for key in ("west", "east", "short", "shared", "manual"):
        service.receipt = record(key)
        definition = service.publish_bench_queue(
            {
                "name": key,
                "stage": "extraction",
                "origin": None,
                "platform": None,
                "qc_state": None,
            }
        )
        labware.properties(service.receipt)["result"] = definition
        service.catalog[key] = service.receipt
    return service


def decide(owner, key, **data):
    return owner.execute(
        queues.SELECT, SELECT | data, operation=ACTION["operation"], operation_key=key
    )


def test_five_eligible_one_selection_one_replay_and_one_conflict(owner):
    before = owner.item_queues("item")
    assert len(before["eligible"]) == 5 and before["assignment"] is None
    result = decide(owner, "first")
    assert result["reason"] == SELECT["reason"] and result["rule_revision"] == "west"
    assert decide(owner, "first") == {**result, "replayed": True}
    with pytest.raises(RevisionConflict, match="different command"):
        decide(owner, "first", queue_euid="east")
    with pytest.raises(RevisionConflict, match="selection changed"):
        decide(owner, "second", queue_euid="east")
    view = owner.item_queues("item")
    assert len(view["history"]) == 1 and len(view["eligible"]) == 5
    assert view["assignment"]["receipt_euid"] == "first"
    assert view["reservation"] is None and view["claimed_by"] is None
    with pytest.raises(RevisionConflict, match="current queue"):
        queues.check_claim(owner, owner.item_record, {})
    queues.check_claim(owner, owner.item_record, {"queue_assignment_euid": "first"})


def test_two_clients_choose_from_the_same_screen(owner, monkeypatch):
    # Independent commands share the item, lineage and simulated transaction lock.
    seen = owner.item_queues("item")["last_event_euid"]
    start = Barrier(2)
    item_lock = Lock()

    def lock(session, records):
        if records == [owner.item_record]:
            start.wait()
            item_lock.acquire()
            session.has_lock = True

    monkeypatch.setattr(queues, "lock_records", lock)

    def select(destination):
        client = copy(owner)
        client.session = Record(has_lock=False)
        client.receipt = record("choice-" + destination)
        try:
            result = client.select_bench_queue(
                SELECT | {"queue_euid": destination, "expected_event_euid": seen}
            )
            labware.properties(client.receipt)["result"] = result
            return result["queue_euid"]
        except RevisionConflict:
            return "conflict"
        finally:
            if client.session.has_lock:
                item_lock.release()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(select, ("east", "west")))
    view = owner.item_queues("item")
    assert results.count("conflict") == 1 and len(view["history"]) == 1
    assert view["assignment"]["queue_euid"] in results


def test_change_retire_reassign_withdraw_and_reselect_preserve_history(owner):
    decide(owner, "first")
    owner.facts["source_location"] = {
        **owner.facts["source_location"],
        "holder_euid": "other",
    }
    assert "Evidence changed" in owner.item_queues("item")["blocked_reasons"][0]
    with pytest.raises(RevisionConflict, match="Evidence changed"):
        queues.check_claim(owner, owner.item_record, {"queue_assignment_euid": "first"})
    decide(
        owner,
        "second",
        queue_euid="east",
        action="reassign",
        expected_event_euid="first",
    )
    owner.receipt = record("retired")
    owner.retire_bench_queue({"queue_euid": "east", "reason": "Closed"})
    assert "retired" in owner.item_queues("item")["blocked_reasons"][0]
    with pytest.raises(RevisionConflict, match="retired"):
        queues.check_claim(
            owner, owner.item_record, {"queue_assignment_euid": "second"}
        )
    decide(
        owner,
        "removed",
        action="withdraw",
        queue_euid=None,
        expected_event_euid="second",
    )
    with pytest.raises(RevisionConflict, match="current queue"):
        queues.check_claim(owner, owner.item_record, {})
    with pytest.raises(RevisionConflict, match="selection changed"):
        decide(owner, "stale")
    decide(owner, "last", expected_event_euid="removed")
    history = owner.item_queues("item")["history"]
    assert [d["receipt_euid"] for d in history] == [
        "first",
        "second",
        "removed",
        "last",
    ]
    assert history[0]["facts"]["source_location"]["holder_euid"] == "tube"
    assert history[1]["facts"]["source_location"]["holder_euid"] == "other"


def test_roster_cannot_silently_substitute_a_different_queue(owner):
    decide(owner, "first")
    with pytest.raises(RevisionConflict, match="assignment changed"):
        owner.open_bench_batch(
            {
                "stage": "extraction",
                "item_euids": ["item"],
                "expected_assignments": {"item": None},
            }
        )


def test_direct_work_and_formal_selection_respect_holds(owner, monkeypatch):
    monkeypatch.setattr(queues, "_member_statuses", lambda *args: [{"status": "held"}])
    with pytest.raises(RevisionConflict, match="hold"):
        queues.check_claim(owner, owner.item_record, {})
    with pytest.raises(RevisionConflict, match="hold"):
        decide(owner, "on-hold")


def test_only_the_current_signed_task_can_read_its_own_evidence(owner, monkeypatch):
    monkeypatch.setattr(batches, "_binding", lambda *args, **kwargs: BINDING)
    monkeypatch.setattr(batches, "_observed_task", Mock())
    rosters = [
        {
            "batch_euid": "batch",
            "roster_count": 6,
            "processed_count": 5,
            "status": "held",
            "latest_event_euid": "hold",
        }
    ]
    observation = dict(BINDING, workflow_task_id="old", event_euid="hold")
    monkeypatch.setattr(queues, "_rosters", lambda *args: (rosters, [observation]))
    assert owner.queue_status("item", "old")["queue"]["batches"] == rosters
    decide(owner, "first", workflow_task_id="task")
    view = owner.queue_status("item", "task")["queue"]
    assert not view["batches"]
    assert view["assignment"]["queue_euid"] == "west"
    with pytest.raises(LookupError):
        owner.queue_status("item", "old")
    monkeypatch.setattr(
        batches,
        "_binding",
        lambda *args, **kwargs: BINDING | {"workflow_plan": {"euid": "changed"}},
    )
    with pytest.raises(RevisionConflict, match="Test or Plan changed"):
        queues.check_claim(owner, owner.item_record, {"queue_assignment_euid": "first"})
    monkeypatch.setattr(batches, "_binding", lambda *args, **kwargs: BINDING)
    decide(
        owner, "remove", action="withdraw", queue_euid=None, expected_event_euid="first"
    )
    decide(owner, "other", expected_event_euid="remove")
    with pytest.raises(LookupError):
        owner.queue_status("item", "old")


@pytest.mark.parametrize("token", [True, False])
def test_staff_and_service_use_one_owner_command(
    bloom_client, sign_in, storage, monkeypatch, token
):
    user = sign_in(token=token)
    execute = Mock(return_value={"receipt_euid": "selection"})
    monkeypatch.setattr(bench.BenchService, "execute", execute)
    result = bloom_client.post(WRITE + "/queue-assignments", json=ACTION | SELECT)
    assert result.status_code == 200 and result.json()["receipt_euid"] == "selection"
    assert execute.call_args.args[1]["principal"] == user.user_id
    assert execute.call_args.kwargs["operation_key"] == "choose"
    assert (
        bloom_client.post(
            WRITE + "/queues", json=ACTION | {"stage": "quant", "name": "A"}
        ).status_code
        == 403
    )


def test_read_only_cannot_assign_or_retire(bloom_client, sign_in, storage, monkeypatch):
    sign_in(Role.READ_ONLY)
    monkeypatch.setattr(
        bench.BenchService, "item_queues", lambda self, key: {"item_euid": key}
    )
    assert bloom_client.get(READ + "/items/item/queues").json() == {"item_euid": "item"}
    assert (
        bloom_client.post(
            WRITE + "/queue-assignments", json=ACTION | SELECT
        ).status_code
        == 403
    )
    assert (
        bloom_client.post(
            WRITE + "/queue-retirements",
            json=ACTION | {"queue_euid": "west", "reason": "Closed"},
        ).status_code
        == 403
    )
