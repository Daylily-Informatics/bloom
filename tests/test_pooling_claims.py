"""Bloom pooling ownership, with isolated persistence and simulated native locks."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from threading import Barrier, Lock
from types import SimpleNamespace as Row
from unittest.mock import Mock

import pytest
from daylily_tapdb.factory import IdentityClaimOutcome
from daylily_tapdb.revisions import RevisionConflict
from pydantic import ValidationError

from bloom_lims.domain import bench_allocation as allocation
from bloom_lims.domain import pool_policy
from bloom_lims.domain import pooling_queue as queue
from bloom_lims.domain.bench import BenchService
from bloom_lims.domain.index_stock import IndexStockService
from bloom_lims.domain.labware import DERIVED, OPERATION_OUTPUT, properties
from bloom_lims.schemas.index_stock import ComposePool, PoolDraw
from bloom_lims.schemas.labware import TransferRequest


def record(label, **fields):
    return Row(
        uid=label,
        euid=label,
        record_revision=1,
        created_dt=datetime.now(timezone.utc),
        json_addl={"properties": fields},
        lock=Lock(),
    )


@pytest.fixture
def owner(monkeypatch):
    """Run the owner methods against typed links shared by independent callers."""
    links, identities, requests = [], {}, {}
    catalog_lock = Lock()

    def edge(parent, child, relation):
        link = record(f"fixture link {len(links)}", labware={"state": "active"})
        link.parent_instance_uid, link.parent_instance = parent.uid, parent
        link.child_instance_uid, link.child_instance = child.uid, child
        link.relationship_type = relation
        links.append(link)
        return link

    def children(obj, relation):
        return [
            link
            for link in links
            if link.parent_instance_uid == obj.uid
            and link.relationship_type == relation
        ]

    def parents(obj, relation):
        return [
            link
            for link in links
            if link.child_instance_uid == obj.uid and link.relationship_type == relation
        ]

    def identity(session, *, identity_key, properties, tenant_id, **kwargs):
        key = tenant_id, identity_key
        with catalog_lock:
            if key in identities:
                return Row(
                    instance=identities[key], outcome=IdentityClaimOutcome.EXISTING
                )
            obj = record(identity_key, **properties)
            identities[key] = obj
            return Row(instance=obj, outcome="created")

    def lookup(service, portion):
        return identities.get(
            (service.tenant_id, "bloom.bench.allocation/v1:" + portion.euid)
        )

    def update(session, obj, changes, *, expected_revision):
        assert expected_revision == obj.record_revision
        vars(obj).update(changes)
        obj.record_revision += 1

    def demand(label, portion, kind="initial"):
        portion.type = "library"
        obj = record(label)
        requests[label] = (
            obj,
            {
                "request_kind": kind,
                "prior_run_euid": "prior",
                "purpose": "production",
                "platform": "ILMN",
            },
        )
        edge(obj, portion, queue.LIBRARY)
        return obj

    def service(operation, actor="human"):
        return Row(
            session=Row(),
            receipt=record(operation),
            operation_id=operation,
            email=actor + "@example.test",
            bench_actor_id=actor,
            tenant_id="fixture",
            created_objects=[],
            factory=Row(claim_instance_by_identity=identity),
            _edge=edge,
            _lineages_from_parent=children,
            _lineages_to_child=parents,
        )

    def change(svc, obj, kind="library", *, release=None):
        req = {"demand_euid": obj.euid}
        if release is not None:
            req["claim_euid"] = release.euid
        else:
            req["claim_kind"] = kind
        result = queue.change_claim(svc, req, releasing=release is not None)
        properties(svc.receipt)["result"] = {
            "operation_receipt_euid": svc.receipt.euid,
            **result,
        }
        return svc.receipt

    monkeypatch.setattr(queue, "load", lambda svc, key: requests[key])
    monkeypatch.setattr(allocation, "allocation_for", lookup)
    for module in (allocation, queue):
        monkeypatch.setattr(module, "apply_guarded_fields", update)
        monkeypatch.setattr(module, "lock_records", Mock())
    return Row(
        demand=demand, service=service, change=change, lookup=lookup, children=children
    )


@pytest.mark.parametrize("second_actor", ["human", "service"])
def test_racing_demands_share_one_native_allocation(owner, monkeypatch, second_actor):
    library, start = record("library"), Barrier(2)
    requests = [
        (owner.service("first"), owner.demand("request one", library)),
        (owner.service("second", second_actor), owner.demand("request two", library)),
    ]

    def lock(session, rows):
        for row in rows:
            session.transaction.enter_context(row.lock)

    monkeypatch.setattr(allocation, "lock_records", lock)
    monkeypatch.setattr(queue, "lock_records", lock)

    def run(pair):
        svc, demand = pair
        with ExitStack() as svc.session.transaction:
            start.wait(timeout=3)
            try:
                return owner.change(svc, demand)
            except RevisionConflict as exc:
                assert "reserved by a pooling request" in str(exc)
                return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run, requests))
    (winner,) = [r for r in results if r is not None]
    caller = owner.service("reader")
    alloc = owner.lookup(caller, library)
    active = allocation.active_item(caller, alloc)
    assert active.child_instance_uid == winner.uid
    assert allocation.reservation_view(alloc, active)["claim_euid"] == winner.euid
    assert sum(bool(owner.children(obj, queue.CLAIM)) for _, obj in requests) == 1


def test_bench_and_pooling_conflict_per_portion_and_release_independently(owner):
    library, other = record("library"), record("second portion")
    request = owner.demand("request", library)
    second = owner.demand("separate request", other)
    svc, item = owner.service("bench"), record("item", assigned_to="human")
    alloc = allocation.assign(svc, library, item)
    active = allocation.active_item(svc, alloc)
    assert allocation.reservation_view(alloc, active)["claim_euid"] == active.euid
    assert queue._reservation_status(svc, library, None) == "reserved_for_bench"
    with pytest.raises(RevisionConflict, match="bench item"):
        owner.change(owner.service("conflict"), request)
    owner.change(owner.service("independent"), second)
    allocation.free(svc, alloc, item)
    held = owner.change(owner.service("pooling"), request)
    with pytest.raises(RevisionConflict, match="pooling request"):
        allocation.assign(svc, library, item)
    with pytest.raises(RevisionConflict, match="pooling request"):
        allocation.authorize_transfer(svc, [library], None)
    with pytest.raises(RevisionConflict, match="Another operator"):
        owner.change(owner.service("wrong owner", "service"), request, release=held)
    owner.change(owner.service("release"), request, release=held)
    allocation.assign(svc, library, item)
    assert queue._reservation_status(svc, other, None) == "reserved_for_pooling"


def test_old_receipts_cannot_release_or_consume_another_claim(owner):
    library, svc = record("library"), owner.service("composition")
    obj = owner.demand("request", library)
    old = owner.change(owner.service("old"), obj)
    owner.change(owner.service("release"), obj, release=old)
    current = owner.change(owner.service("new"), obj)
    with pytest.raises(RevisionConflict, match="changed"):
        owner.change(owner.service("old release"), obj, release=old)
    for claims in ({}, {obj.euid: old.euid}):
        with pytest.raises(RevisionConflict, match="changed"):
            queue.claims_for_use(
                svc, {"pooling_claim_euids": claims}, [(obj, library)], kind="library"
            )
    request = {"pooling_claim_euids": {obj.euid: current.euid}}
    with pytest.raises(RevisionConflict, match="Another operator"):
        queue.claims_for_use(
            owner.service("other", "service"), request, [(obj, library)], kind="library"
        )
    with pytest.raises(ValueError, match="selected requests"):
        queue.claims_for_use(svc, request, [], kind="library")
    valid = queue.claims_for_use(svc, request, [(obj, library)], kind="library")
    allocation.authorize_transfer(svc, [library], None, pooling_claims=valid)
    queue.finish(svc, [obj])
    assert owner.children(obj, queue.FULFILLED)[0].child_instance == svc.receipt
    assert (
        owner.children(current, "fulfilled_pooling_claim")[0].child_instance
        == svc.receipt
    )
    assert queue._reservation_status(svc, library, None) == "unreserved"


def test_draw_claim_leaves_original_library_alone(owner):
    library = record("library")
    draw = owner.demand("draw", library, "resequencing")
    request = owner.demand("independent request", library)
    with pytest.raises(ValueError, match="resequencing"):
        owner.change(owner.service("bad mode"), request, kind="existing_pool")
    held = owner.change(owner.service("claim draw"), draw, kind="existing_pool")
    physical = owner.change(owner.service("claim library"), request)
    svc = owner.service("record draw")
    body = {
        "run_euid": "later",
        "pooling_demand_euids": [draw.euid],
        "pooling_claim_euids": {draw.euid: held.euid},
    }
    with pytest.raises(RevisionConflict, match="does not cover"):
        queue.claims_for_use(svc, body, [(draw, library)], kind="library")
    queue.fulfill_draw(svc, body, [{"library_euid": library.euid}])
    assert owner.children(draw, queue.FULFILLED)
    assert queue._reservation_status(svc, library, physical) == "reserved"


def test_proposals_are_independent_but_an_unclaimed_request_cannot_use_a_held_source(
    owner,
):
    library, well = record("library"), record("well")
    first = owner.demand("first", library)
    second = owner.demand("second", library)
    held = owner.change(owner.service("claimed library"), first)
    svc = owner.service("proposed use")
    svc._holder = lambda key: well
    svc._lineages_to_child = lambda obj, relation: [Row(parent_instance=well)]
    req = {
        "platform": "ILMN",
        "purpose": "production",
        "pooling_demand_euids": [second.euid],
        "source_well_euids": [well.euid],
    }
    assert queue.validate_selection(svc, req, [second.euid]) == [second]
    with pytest.raises(RevisionConflict, match="pooling request"):
        queue.authorize_selection(svc, req, [library])
    # A shared physical observation can fulfill both requests in one transaction.
    req.update(
        pooling_demand_euids=[first.euid, second.euid],
        pooling_claim_euids={first.euid: held.euid},
    )
    assert queue.authorize_selection(svc, req, [library]) == [first, second]


def test_historical_claim_needs_explicit_closure_and_no_automatic_allocation(owner):
    library, svc = record("library"), owner.service("read")
    obj = owner.demand("request", library)
    old = record("historical", result={"actor_euid": svc.bench_actor_id})
    svc._edge(obj, old, queue.CLAIM)
    assert queue._reservation_status(svc, library, old) == "needs_reconciliation"
    with pytest.raises(RevisionConflict, match="Reconcile"):
        queue.claims_for_use(
            svc,
            {"pooling_claim_euids": {obj.euid: old.euid}},
            [(obj, library)],
            kind="library",
        )
    owner.change(owner.service("explicit release"), obj, release=old)
    assert owner.lookup(svc, library) is None
    owner.change(owner.service("new claim"), obj)


def test_unclaimed_use_advances_the_native_revision_without_holding_stock(owner):
    library, svc = record("library"), owner.service("physical use")
    library.type = "library"
    allocation.authorize_transfer(svc, [library], None)
    alloc = owner.lookup(svc, library)
    assert properties(alloc)["last_use_operation_id"] == svc.operation_id
    assert allocation.active_item(svc, alloc) is None
    revision = alloc.record_revision
    allocation.authorize_transfer(owner.service("later use"), [library], None)
    assert alloc.record_revision > revision


def test_transfer_keeps_the_exact_bench_assignment_across_both_legs(owner, monkeypatch):
    source, middle = record("original"), record("intermediate")
    source.type = middle.type = "sample"
    location = {
        "holder_euid": "original holder",
        "placement_lineage_euid": "placement",
        "position_lineage_euid": None,
    }
    monkeypatch.setattr(BenchService, "_location", lambda service, obj: location)
    svc = owner.service("first leg")
    item = record("item", assigned_principal="human", claimed_location=location)
    alloc = allocation.assign(svc, source, item)
    claim = allocation.active_item(svc, alloc).euid
    request = {"bench_item_euid": item.euid, "bench_claim_euid": claim}
    allocation.authorize_transfer(svc, [source], **request, transfer_kind="transfer")
    properties(svc.receipt)["command"] = {
        "method": "transfer",
        "request": {"kind": "transfer", **request},
    }
    svc._edge(source, middle, DERIVED)
    svc._edge(svc.receipt, middle, OPERATION_OUTPUT)
    next_leg = owner.service("second leg")
    allocation.authorize_transfer(
        next_leg, [middle], **request, transfer_kind="extraction"
    )
    allocation.free(svc, alloc, item)
    with pytest.raises(RevisionConflict, match="no matching"):
        allocation.authorize_transfer(
            svc, [source], **request, transfer_kind="transfer"
        )
    allocation.assign(svc, source, item)
    for portion, kind in ((source, "transfer"), (middle, "extraction")):
        with pytest.raises(RevisionConflict, match="reservation changed"):
            allocation.authorize_transfer(
                next_leg, [portion], **request, transfer_kind=kind
            )
    request["bench_claim_euid"] = allocation.active_item(svc, alloc).euid
    with pytest.raises(RevisionConflict, match="different bench assignment"):
        allocation.authorize_transfer(
            next_leg, [middle], **request, transfer_kind="extraction"
        )


def test_generic_transfer_requires_paired_bench_identifiers():
    request = {
        "operation_key": "pick",
        "operation": "Transfer",
        "source_holder_euids": ["source"],
        "destination_holder_euid": "destination",
        "material_template_code": "material/sample/gdna/2.1",
        "name": "material",
        "kind": "transfer",
    }
    assert "bench_claim_euid" not in TransferRequest(**request).model_dump()
    with pytest.raises(ValidationError, match="assignment"):
        TransferRequest(**request, bench_item_euid="item")
    with pytest.raises(ValidationError, match="assignment"):
        TransferRequest(**request, bench_claim_euid="assignment")
    body = TransferRequest(
        **request, bench_item_euid="item", bench_claim_euid="assignment"
    )
    assert body.model_dump()["bench_claim_euid"] == "assignment"


@pytest.mark.parametrize("token", [False, True])
def test_claim_api_exposes_original_receipt_and_current_state(
    bloom_client, sign_in, storage, monkeypatch, token
):
    user = sign_in(token=token)
    result = {"replayed": True, "operation_receipt_euid": "original"}
    execute = Mock(return_value=result)
    monkeypatch.setattr(IndexStockService, "execute", execute)
    monkeypatch.setattr(
        queue, "row", lambda *args: {"state": "available", "claim": None}
    )
    route = "/api/v1/lab-actions/labware/bench/pooling-demands/request"
    action = {"operation": "Claim pooling work", "operation_key": "claim key"}
    response = bloom_client.post(
        route + "/claims", json={**action, "claim_kind": "library"}
    )
    assert response.status_code == 200
    assert response.json() == {
        "state": "available",
        "claim": None,
        "command_receipt": result,
    }
    assert execute.call_args.args[1]["actor_euid"] == user.user_id
    assert execute.call_args.args[1]["demand_euid"] == "request"
    assert bloom_client.post(route + "/releases", json=action).status_code == 422
    release = {
        "operation": "Release",
        "operation_key": "release key",
        "claim_euid": "original",
    }
    assert bloom_client.post(route + "/releases", json=release).status_code == 200
    assert execute.call_args.args[1]["claim_euid"] == "original"


def test_claim_identity_is_separate_from_the_physical_proposal():
    common = {
        "operation_key": "use",
        "operation": "Use",
        "pooling_demand_euids": ["request"],
    }
    claim = {"request": "claim"}
    selection = dict(
        common,
        platform="ILMN",
        purpose="production",
        name="pool",
        destination_tube_euid="tube",
        source_well_euids=["source"],
        proposal_euid="proposal",
        decision_receipt_euid="decision",
    )
    ordinary = ComposePool(**selection).model_dump()
    held = ComposePool(**selection, pooling_claim_euids=claim).model_dump()
    assert "pooling_claim_euids" not in ordinary
    assert held["pooling_claim_euids"] == claim
    assert pool_policy.physical_selection(ordinary) == pool_policy.physical_selection(
        held
    )
    draw = PoolDraw(
        **common,
        pool_euid="pool",
        source_tube_euid="tube",
        expected_pool_revision=1,
        run_euid="run",
        carrier_euid="carrier",
        pooling_claim_euids=claim,
    )
    assert draw.model_dump()["pooling_claim_euids"] == claim
