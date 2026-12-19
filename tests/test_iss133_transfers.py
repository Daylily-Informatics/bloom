"""Offline tests for typed sequence lineage and the OWY-only write boundary."""

from types import SimpleNamespace as Obj
from unittest.mock import Mock, call
from uuid import uuid4

import pytest
from daylily_tapdb.euid import HISTORICAL_SPEC_VERSION, SPEC_VERSION
from daylily_tapdb.revisions import RevisionConflict
from pydantic import ValidationError

from bloom_lims.api.v1.observed_runs import TransferReport
from bloom_lims.domain import sequence_transfers as domain
from bloom_lims.domain.labware import OWY_ASSERTION, labware_edge, reference_provenance


def _pair(prefix, revision):
    return dict(
        prefix_euid=prefix,
        prefix_euid_spec_version=HISTORICAL_SPEC_VERSION,
        target_euid=revision,
        target_euid_spec_version=SPEC_VERSION,
        target_tenant_id=None,
    )


SOURCE = _pair("source-prefix", "source-revision")
COPY = _pair("copied-prefix", "copied-revision")
REPORT = dict(
    operation_key="fixture-copy",
    operation="Copy",
    transfer_euid="attempt",
    sequence=1,
    attempt_key="owy-fixture",
    state="copying",
    evidence={"bytes": 13},
)


@pytest.mark.parametrize(
    "state,source,transferred",
    [
        ("copying", None, COPY),
        ("failed", None, COPY),
        ("copy_succeeded", None, None),
        ("registered", SOURCE, None),
        ("registered", SOURCE, _pair("same", "same")),
    ],
)
def test_only_registered_copy_can_expose_transferred_revision(
    state, source, transferred
):
    with pytest.raises(ValidationError):
        TransferReport(
            **(
                REPORT
                | dict(
                    state=state,
                    source_revision=source,
                    transferred_revision=transferred,
                )
            )
        )


@pytest.mark.parametrize(
    "state,new",
    [
        ("copy_succeeded", "failed"),
        ("registered", "copying"),
        ("failed", "registered"),
        ("copying", "registered"),
        ("started", "registered"),
        ("registered", "registered"),
    ],
)
def test_terminal_or_premature_transition_is_rejected(state, new):
    with pytest.raises(RevisionConflict):
        domain.validate_transition(
            REPORT | dict(sequence=0, state=state), REPORT | dict(state=new)
        )


def test_registration_repairs_copy_without_restarting_it():
    previous = REPORT | dict(state="started", sequence=0)
    for index, state in enumerate(
        ["copying", "copying", "copy_succeeded", "registered"], start=1
    ):
        report = REPORT | dict(sequence=index, state=state)
        domain.validate_transition(previous, report)
        for update in ({"sequence": index + 1}, {"attempt_key": "other"}):
            with pytest.raises(RevisionConflict):
                domain.validate_transition(previous, report | update)
        previous = report


def test_only_assigned_registrar_can_record_transfer(
    bloom_client, sign_in, storage, monkeypatch
):
    registrar = sign_in(token=True)
    path = "/api/v1/lab-actions/labware/sequence-transfers/report"
    monkeypatch.setenv("BLOOM_OWY_REGISTRAR_EUID", "other")
    assert bloom_client.post(path, json=REPORT).status_code == 403
    storage.assert_not_called()
    monkeypatch.setenv("BLOOM_OWY_REGISTRAR_EUID", registrar.user_id)
    execute = Mock(return_value={"state": "copying"})
    monkeypatch.setattr(domain.SequenceTransferService, "execute", execute)
    assert bloom_client.post(path, json=REPORT).json() == {"state": "copying"}
    assert execute.call_args.args[0] == "report_transfer"
    assert execute.call_args.kwargs["operation_key"] == "fixture-copy"


def test_revision_reader_rejects_unbound_or_unrelated_sequencer():
    service = Mock()
    run = Obj(
        subtype="ilmn",
        json_addl={
            "properties": {
                "source_system": "offwithyou-seqnas-xfer",
                "run_type": "illumina",
            }
        },
    )
    instrument = Obj(
        euid="observed-instrument",
        category="equipment",
        type="sequencer",
        version="2.1",
        subtype="ilmn",
        json_addl={
            "properties": {
                "identifier_source": "offwithyou-seqnas-xfer",
                "observed_identifier": "TESTING-ONT",
            }
        },
    )
    edge = Obj(parent_instance=instrument)
    service._require.return_value = instrument
    for linked in ([], [edge, edge], [edge]):
        service._lineages_to_child.return_value = linked
        with pytest.raises(PermissionError):
            domain.SequenceTransferService._revision_reader(service, run)
    instrument.json_addl["properties"].update(
        identifier_source="other", observed_identifier="TESTING-ILMN"
    )
    with pytest.raises(PermissionError):
        domain.SequenceTransferService._revision_reader(service, run)


@pytest.mark.parametrize(
    "subtype,run_type,identifier,grant",
    [
        ("ont", "ont", "TESTING-ONT", domain.TestingReader.ONT),
        ("ilmn", "illumina", "TESTING-ILMN", domain.TestingReader.ILMN),
    ],
)
def test_typed_revision_binding_and_attempt_history(
    monkeypatch, subtype, run_type, identifier, grant
):
    tenant = uuid4()
    source = SOURCE | {"target_tenant_id": str(tenant)}
    revised = source | {"target_euid": "re-basecall"}
    copied = COPY | {"target_tenant_id": str(tenant)}
    reader = Mock(side_effect=lambda pair, tenant_id, **options: pair.copy())
    monkeypatch.setattr(domain, "resolve_revision", reader)
    run = Obj(
        euid="observed",
        euid_spec_version=SPEC_VERSION,
        uid=uuid4(),
        category="data",
        type="sequencing-run",
        version="2.1",
        subtype=subtype,
        json_addl={
            "properties": {
                "registration_kind": "observed-dataset",
                "source_system": "offwithyou-seqnas-xfer",
                "run_type": run_type,
            }
        },
    )
    instrument = Obj(
        euid="observed-instrument",
        uid=uuid4(),
        category="equipment",
        type="sequencer",
        version="2.1",
        subtype=subtype,
        json_addl={
            "properties": {
                "identifier_source": "offwithyou-seqnas-xfer",
                "observed_identifier": identifier,
            }
        },
    )
    nodes = {run.euid: run, instrument.euid: instrument}
    edges, refs, claims = [], {}, {}
    service = domain.SequenceTransferService(
        Mock(),
        tenant_id=tenant,
        email="operator@staff.example.invalid",
        domain_code="Z",
        owner_repo_name="bloom",
    )
    service._require = nodes.__getitem__
    service._edge = lambda parent, child, role: edges.append(
        Obj(
            parent_instance=parent,
            child_instance=child,
            parent_instance_uid=parent.uid,
            relationship_type=role,
        )
    )
    service._edge(instrument, run, "run_sequencer")
    service._lineages_from_parent = lambda obj, role: [
        e for e in edges if e.parent_instance is obj and e.relationship_type == role
    ]
    service._lineages_to_child = lambda obj, role: [
        e for e in edges if e.child_instance is obj and e.relationship_type == role
    ]
    service._record_reference = lambda request, target: refs.setdefault(
        request["source_euid"], []
    ).append({"relationship_type": request["relationship_type"], **target})
    # Native reference reads serialize the target tenant UUID as a string.
    monkeypatch.setattr(
        domain,
        "TapDBObjectTarget",
        lambda **kw: {**kw, "target_tenant_id": str(kw["target_tenant_id"])},
    )
    monkeypatch.setattr(domain, "lock_records", lambda *args: None)
    monkeypatch.setattr(
        domain,
        "apply_guarded_fields",
        lambda session, obj, values, **kw: vars(obj).update(values),
    )

    def refs_for(obj, *, assertion_authority, cursor):
        assert assertion_authority == OWY_ASSERTION
        return {"items": refs.get(obj.euid, []), "page": {"next_cursor": None}}

    monkeypatch.setattr(
        domain,
        "ExternalReferenceService",
        lambda session: Obj(list_for_source=refs_for),
    )

    def claim(session, *, identity_key, properties, **kwargs):
        assert (
            kwargs["tenant_id"] == service.tenant_id
            and kwargs["template_code"] == domain.TRANSFER
        )
        if identity_key in claims:
            return Obj(
                instance=claims[identity_key],
                outcome=domain.IdentityClaimOutcome.EXISTING,
            )
        transfer = Obj(
            euid=properties["attempt_key"],
            uid=uuid4(),
            is_deleted=False,
            record_revision=1,
            euid_spec_version=SPEC_VERSION,
            category="data",
            type="seq-data-xfer",
            subtype="owy",
            version="1.0",
            json_addl={"properties": properties},
        )
        nodes[transfer.euid] = claims[identity_key] = transfer
        return Obj(instance=transfer, outcome=domain.IdentityClaimOutcome.CREATED)

    service.factory = Obj(claim_instance_by_identity=claim)

    def act(fn, **payload):
        service.receipt = Obj(uid=uuid4(), euid=str(uuid4()), is_deleted=False)
        return fn(payload)

    for pair in [source, source, revised]:
        act(service.register_output, run_euid=run.euid, source_revision=pair)
    with pytest.raises(RevisionConflict):
        act(
            service.register_output,
            run_euid=run.euid,
            source_revision=source | {"prefix_euid": "wrong-prefix"},
        )
    assert reader.call_args_list == [
        call(source, tenant, reader=grant),
        call(revised, tenant, reader=grant),
    ]
    outputs = domain.available_prefix_revisions(service, run)
    assert len(outputs) == 2 and not claims
    assert all(item["transfer_euid"] is None for item in outputs)
    assert outputs[0]["dewey_prefix_euid_spec_version"] == HISTORICAL_SPEC_VERSION
    assert outputs[0]["dewey_euid_spec_version"] == SPEC_VERSION
    assert outputs[0]["dewey_tenant_id"] == str(tenant)
    destination = "s3://example.invalid/output/"
    for attempt in ("first", "second", "third"):
        request = dict(
            run_euid=run.euid,
            attempt_key=attempt,
            target_uri=destination,
            source_revision=source,
        )
        receipt = act(service.begin_transfer, **request)
        assert act(service.begin_transfer, **request) == receipt
        with pytest.raises(RevisionConflict):
            act(
                service.begin_transfer,
                **(request | dict(target_uri="s3://example.invalid/other/")),
            )
        report = dict(transfer_euid=receipt["transfer_euid"], attempt_key=attempt)
        if attempt == "first":
            act(service.report_transfer, **report, sequence=1, state="failed")
            continue
        act(
            service.report_transfer,
            **report,
            sequence=1,
            state="copy_succeeded",
            source_revision=source,
        )
        assert not any(
            row["transfer_euid"] == attempt
            for row in domain.available_prefix_revisions(service, run)
        )
        act(
            service.report_transfer,
            **report,
            sequence=2,
            state="registered",
            transferred_revision=copied,
        )
    assert len(claims) == 3
    items = domain.available_prefix_revisions(service, run)
    assert [row["transfer_euid"] for row in items] == [None, None, "second", "third"]
    assert items[-1]["dewey_prefix_revision_euid"] == copied["target_euid"]
    assert len(service._lineages_from_parent(run, "produced")) == 2
    # Stored bindings, attempt replays, failures and projections are all local.
    assert reader.call_args_list == [
        call(source, tenant, reader=grant),
        call(revised, tenant, reader=grant),
        call(copied, tenant, reader=grant, transferred_uri=destination),
        call(copied, tenant, reader=grant, transferred_uri=destination),
    ]


def test_compact_provenance_keeps_operation_owner():
    receipt = Obj(euid="receipt", operation_id="x" * 450)
    serialized = reference_provenance(receipt, receipt.operation_id)
    assert '"source_evidence":"revision"' in reference_provenance(receipt, "revision")
    assert len(serialized) <= 512
    edge = Obj(json_addl={"properties": {"assertion_provenance": serialized}})
    assert labware_edge(edge)["operation_receipt_euid"] == receipt.euid
