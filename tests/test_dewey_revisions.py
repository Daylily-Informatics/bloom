"""Offline contracts for Bloom's scoped OWY revision lookup."""

import json
from secrets import token_urlsafe
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from daylily_tapdb.euid import HISTORICAL_SPEC_VERSION, SPEC_VERSION
from daylily_tapdb.revisions import RevisionConflict

from bloom_lims.domain.sequence_transfers import SequenceTransferService
from bloom_lims.integrations import dewey_revisions as reader

ORIGIN = "https://dewey.example.test"
TRANSFERRED = "s3://example.invalid/output/"
TOKEN_FILE = "BLOOM_DEWEY_OWY_REVISION_TOKEN_FILE"
ILMN_TOKEN_FILE = "BLOOM_DEWEY_OWY_REVISION_ILMN_TOKEN_FILE"
ONT = reader.TestingReader.ONT
ILMN = reader.TestingReader.ILMN


@pytest.fixture
def lookup(tmp_path, monkeypatch):
    monkeypatch.delenv(reader.RUNS_SETTING, raising=False)
    tenant = uuid4()
    claim = {
        "prefix_euid": "source-prefix",
        "prefix_euid_spec_version": HISTORICAL_SPEC_VERSION,
        "target_euid": "source-revision",
        "target_euid_spec_version": SPEC_VERSION,
        "target_tenant_id": str(tenant),
    }
    owner = {
        "kind": "prefix_revision",
        "prefix_euid": claim["prefix_euid"],
        "prefix_euid_spec_version": HISTORICAL_SPEC_VERSION,
        "revision_euid": claim["target_euid"],
        "euid_spec_version": SPEC_VERSION,
        "tenant_id": str(tenant),
        "backend": "s3",
        "storage_uri": TRANSFERRED,
        "processing_context": {
            "platform": "ONT",
            "purpose": "sequencing_qc",
            "data_use": "testing",
            "result_input_eligible": False,
        },
        "manifest": {"instrument_id": "TESTING-ONT", "run_type": "ont"},
    }
    token = "dewey_owy_" + token_urlsafe(32)
    path = tmp_path / "reader"
    path.write_text(token + "\n", encoding="ascii")
    monkeypatch.setenv(TOKEN_FILE, str(path))
    # The dedicated reader is usable even when the general integration is disabled.
    config = SimpleNamespace(base_url=ORIGIN, timeout_seconds=7, enabled=False)
    monkeypatch.setattr(reader, "get_settings", lambda: SimpleNamespace(dewey=config))
    case = SimpleNamespace(
        tenant=tenant,
        claim=claim,
        owner=owner,
        config=config,
        path=path,
        token=token,
        requests=[],
        respond=lambda request: httpx.Response(200, json=owner),
    )
    client = httpx.Client

    def transport(request):
        case.requests.append(request)
        return case.respond(request)

    def open_client(**settings):
        assert settings["trust_env"] is False
        assert settings["follow_redirects"] is False
        assert settings["timeout"] == config.timeout_seconds
        return client(transport=httpx.MockTransport(transport), **settings)

    monkeypatch.setattr(reader.httpx, "Client", open_client)
    return case


@pytest.fixture
def ilmn_token(lookup, monkeypatch):
    token = "dewey_owy_" + token_urlsafe(32)
    path = lookup.path.with_name("ilmn-reader")
    path.write_text(token, encoding="ascii")
    monkeypatch.setenv(ILMN_TOKEN_FILE, str(path))
    return token


@pytest.mark.parametrize("backend", ["local", "s3"])
@pytest.mark.parametrize("source", [ONT, ILMN])
def test_exact_owner_lookup_uses_dedicated_reader_only(
    lookup, backend, source, ilmn_token
):
    expected = lookup.token
    if source is ILMN:
        expected = ilmn_token
        lookup.owner["processing_context"]["platform"] = "ILMN"
        lookup.owner["manifest"] = {
            "instrument_id": "TESTING-ILMN",
            "run_type": "illumina",
        }
    uri = None
    if backend == "local":
        lookup.owner.update(backend="local", storage_uri="test-host:/incoming/run/")
    else:
        uri = TRANSFERRED
    pair = reader.resolve_revision(
        lookup.claim, lookup.tenant, reader=source, transferred_uri=uri
    )
    assert pair == lookup.claim
    (request,) = lookup.requests
    assert request.method == "GET"
    assert str(request.url) == ORIGIN + "/api/v1/prefix-revisions/source-revision"
    assert request.headers["Authorization"] == "Bearer " + expected
    assert "Cookie" not in request.headers


def test_ilmn_requires_its_own_reader_before_any_request(lookup, monkeypatch):
    monkeypatch.delenv(ILMN_TOKEN_FILE, raising=False)
    with pytest.raises(reader.RevisionReaderUnavailable):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ILMN)
    assert not lookup.requests


def test_ilmn_denial_does_not_try_ont(lookup, ilmn_token):
    lookup.respond = lambda request: httpx.Response(403)
    with pytest.raises(PermissionError):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ILMN)
    (request,) = lookup.requests
    assert request.headers["Authorization"] == "Bearer " + ilmn_token


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("manifest", "instrument_id", "TESTING-ILMN"),
        ("manifest", "run_type", "illumina"),
        ("processing_context", "platform", "ILMN"),
        ("processing_context", "purpose", "product"),
        ("processing_context", "data_use", "production"),
        ("processing_context", "result_input_eligible", True),
    ],
)
def test_owner_revision_must_match_testing_source(lookup, section, key, value):
    lookup.owner[section][key] = value
    with pytest.raises(RevisionConflict):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ONT)
    assert len(lookup.requests) == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("prefix_euid", "different-prefix"),
        ("revision_euid", "different-revision"),
        ("prefix_euid_spec_version", SPEC_VERSION),
        ("euid_spec_version", HISTORICAL_SPEC_VERSION),
        ("tenant_id", None),
        pytest.param("tenant_id", str(uuid4()), id="other-tenant"),
    ],
)
def test_owner_declarations_must_match_both_identities_and_scope(lookup, field, value):
    lookup.owner[field] = value
    with pytest.raises(RevisionConflict):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ONT)


@pytest.mark.parametrize(
    "tenant", [None, pytest.param(str(uuid4()), id="other-tenant")]
)
def test_missing_or_foreign_claim_tenant_stops_before_io(lookup, tenant):
    lookup.claim["target_tenant_id"] = tenant
    with pytest.raises(PermissionError):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ONT)
    assert not lookup.requests


@pytest.mark.parametrize("revision", ["../records", "a/b", "revision?access=1"])
def test_lookup_cannot_change_the_target_route(lookup, revision):
    lookup.claim["target_euid"] = revision
    with pytest.raises(ValueError):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ONT)
    assert not lookup.requests


@pytest.mark.parametrize(
    "change",
    [
        {"backend": "local"},
        {"storage_uri": TRANSFERRED + "subfolder/"},
        {"storage_uri": TRANSFERRED.rstrip("/")},
    ],
)
def test_registered_transfer_needs_exact_s3_location(lookup, change):
    lookup.owner.update(change)
    with pytest.raises(RevisionConflict):
        reader.resolve_revision(
            lookup.claim, lookup.tenant, reader=ONT, transferred_uri=TRANSFERRED
        )


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "http://dewey.example.test",
        "https://user@dewey.example.test",
        "https://[::1",
        ORIGIN + ":invalid",
        ORIGIN + "/api/",
        ORIGIN + "?tenant=other",
        ORIGIN + "#fragment",
    ],
)
def test_rejects_non_origin_configuration_before_io(lookup, origin):
    lookup.config.base_url = origin
    with pytest.raises(reader.RevisionReaderUnavailable):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ONT)
    assert not lookup.requests


@pytest.mark.parametrize("file", ["absent", "relative", "missing", "generic", "mixed"])
def test_general_service_token_never_substitutes_for_reader(lookup, monkeypatch, file):
    lookup.config.token = token_urlsafe(32)
    if file == "absent":
        monkeypatch.delenv(TOKEN_FILE)
    elif file == "relative":
        monkeypatch.setenv(TOKEN_FILE, "relative-reader")
    elif file == "missing":
        monkeypatch.setenv(TOKEN_FILE, str(lookup.path.with_name("absent")))
    elif file == "generic":
        lookup.path.write_text(lookup.config.token, encoding="ascii")
    else:
        lookup.path.write_text(lookup.token + "\n" + lookup.token, encoding="ascii")
    with pytest.raises(reader.RevisionReaderUnavailable) as exc:
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ONT)
    assert not lookup.requests
    assert lookup.token not in str(exc.value)
    assert lookup.config.token not in str(exc.value)


@pytest.mark.parametrize("status", [403, 404])
def test_scope_denial_and_hidden_receipt_are_not_transient(lookup, status):
    lookup.respond = lambda request: httpx.Response(status)
    with pytest.raises(PermissionError):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ONT)
    assert len(lookup.requests) == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302, headers={"Location": "https://other.example.test"}),
        httpx.Response(401),
        httpx.Response(503),
        httpx.Response(200, text="incomplete"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"kind": "prefix"}),
    ],
)
def test_unusable_owner_response_never_follows_redirects_or_retries(lookup, response):
    lookup.respond = lambda request: response
    with pytest.raises(reader.RevisionReaderUnavailable):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ONT)
    assert len(lookup.requests) == 1


def test_timeout_sanitizes_transport_errors(lookup):
    def timeout(request):
        raise httpx.ReadTimeout(lookup.token, request=request)

    lookup.respond = timeout
    with pytest.raises(reader.RevisionReaderUnavailable) as exc:
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ONT)
    assert lookup.token not in str(exc.value)
    assert len(lookup.requests) == 1


def run_uri(instrument, name):
    return f"s3://example-bucket/basecalls/testing/site/{instrument.instrument_id}/2026/{name}/"


def bind_runs(lookup, monkeypatch, instrument):
    paths = {}
    tokens = {}
    for name in ("first", "second"):
        path = lookup.path.with_name(name)
        token = "dewey_owy_" + token_urlsafe(32)
        path.write_text(token, encoding="ascii")
        tokens[name] = token
        paths[run_uri(instrument, name)] = {
            "platform": instrument.name,
            "tenant_id": str(lookup.tenant),
            "token_file": str(path),
        }
    monkeypatch.setenv(reader.RUNS_SETTING, json.dumps(paths))
    return paths, tokens


@pytest.mark.parametrize("instrument", list(reader.TestingReader))
def test_local_source_and_registered_copy_use_the_exact_run_reader(
    lookup, monkeypatch, instrument
):
    _, tokens = bind_runs(lookup, monkeypatch, instrument)
    uri = run_uri(instrument, "second")
    source = "offwithyou-seqnas-xfer"
    subtype = instrument.name.lower()
    run = SimpleNamespace(
        subtype=subtype,
        json_addl={
            "properties": {
                "storage_uri": uri,
                "run_name": "second",
                "source_system": source,
                "run_type": instrument.run_type,
            }
        },
    )
    sequencer = SimpleNamespace(
        euid="sequencer",
        category="equipment",
        type="sequencer",
        subtype=subtype,
        version="2.1",
        json_addl={
            "properties": {
                "identifier_source": source,
                "observed_identifier": instrument.instrument_id,
            }
        },
    )
    service = SimpleNamespace(
        tenant_id=lookup.tenant,
        _require=lambda euid: sequencer,
        _lineages_to_child=lambda obj, role: [
            SimpleNamespace(parent_instance=sequencer)
        ],
    )
    transfer = SimpleNamespace(json_addl={"properties": {"target_uri": uri}})
    selected = SequenceTransferService._revision_reader(service, run, transfer=transfer)
    lookup.owner["processing_context"]["platform"] = instrument.name
    lookup.owner["manifest"].update(
        run_name="second",
        run_type=instrument.run_type,
        instrument_id=instrument.instrument_id,
    )
    lookup.owner.update(
        backend="local",
        namespace="testing",
        storage_uri=f"test-host:/archive/{instrument.instrument_id}/second/",
    )
    assert (
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=selected)
        == lookup.claim
    )
    copy = lookup.claim | {"prefix_euid": "copy-prefix", "target_euid": "copy-revision"}
    lookup.owner.update(
        backend="s3",
        namespace=None,
        storage_uri=uri,
        prefix_euid=copy["prefix_euid"],
        revision_euid=copy["target_euid"],
    )
    assert (
        reader.resolve_revision(
            copy, lookup.tenant, reader=selected, transferred_uri=uri
        )
        == copy
    )
    direct = SequenceTransferService._revision_reader(service, run)
    assert reader.resolve_revision(copy, lookup.tenant, reader=direct) == copy
    assert [r.headers["Authorization"] for r in lookup.requests] == [
        "Bearer " + tokens["second"]
    ] * 3
    transfer.json_addl["properties"]["target_uri"] = run_uri(instrument, "first")
    with pytest.raises(PermissionError):
        SequenceTransferService._revision_reader(service, run, transfer=transfer)


def test_explicit_scopes_do_not_share_a_reader_or_retry_single_settings(
    lookup, monkeypatch, ilmn_token
):
    _, tokens = bind_runs(lookup, monkeypatch, ILMN)
    uri = run_uri(ILMN, "first")
    run = {"storage_uri": uri, "run_name": "first"}
    for instrument, tenant, target in [
        (ONT, lookup.tenant, uri),
        (ILMN, uuid4(), uri),
        (ILMN, lookup.tenant, run_uri(ILMN, "second")),
        (ILMN, lookup.tenant, uri + "unregistered/"),
        (ILMN, lookup.tenant, uri.rstrip("/")),
    ]:
        with pytest.raises(PermissionError):
            reader.reader_for_run(instrument, tenant, run, target_uri=target)
    with pytest.raises(reader.RevisionReaderUnavailable):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=ILMN)
    selected = reader.reader_for_run(ILMN, lookup.tenant, run)
    lookup.respond = lambda request: httpx.Response(404)
    with pytest.raises(PermissionError):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=selected)
    (request,) = lookup.requests
    assert request.headers["Authorization"] == "Bearer " + tokens["first"]


@pytest.mark.parametrize(
    "change",
    [
        {"manifest": {"run_name": "elsewhere"}},
        {
            "backend": "local",
            "namespace": "test",
            "storage_uri": "test:/archive/elsewhere/",
        },
        {"backend": "s3", "storage_uri": run_uri(ONT, "second")},
    ],
)
def test_reject_another_owner_run(lookup, monkeypatch, change):
    bind_runs(lookup, monkeypatch, ONT)
    run = {"storage_uri": run_uri(ONT, "first"), "run_name": "first"}
    lookup.owner.update(storage_uri=run["storage_uri"])
    lookup.owner["manifest"]["run_name"] = run["run_name"]
    if "manifest" in change:
        lookup.owner["manifest"].update(change["manifest"])
    else:
        lookup.owner.update(change)
    selected = reader.reader_for_run(ONT, lookup.tenant, run)
    with pytest.raises(RevisionConflict):
        reader.resolve_revision(lookup.claim, lookup.tenant, reader=selected)


def test_reject_invalid_or_ambiguous_deployment_maps(lookup, monkeypatch):
    paths, _ = bind_runs(lookup, monkeypatch, ONT)
    uri = run_uri(ONT, "first")
    run = {"storage_uri": uri, "run_name": "first"}
    entry = paths[uri]
    duplicate = json.dumps({uri: entry})[1:-1]
    for malformed in (
        "",
        "{}",
        "{" + duplicate + "," + duplicate + "}",
        json.dumps({uri: entry | {"platform": "ILMN"}}),
        json.dumps({uri: entry | {"tenant_id": "wrong"}}),
        json.dumps({uri: entry | {"token_file": "relative"}}),
        json.dumps({uri: entry | {"token": "inline"}}),
        json.dumps({uri.rstrip("/"): entry}),
        json.dumps({uri: entry, run_uri(ONT, "second"): entry}),
        json.dumps({uri.replace("/site/", "/../"): entry}),
    ):
        monkeypatch.setenv(reader.RUNS_SETTING, malformed)
        with pytest.raises(reader.RevisionReaderUnavailable):
            reader.reader_for_run(ONT, lookup.tenant, run)
    assert not lookup.requests
