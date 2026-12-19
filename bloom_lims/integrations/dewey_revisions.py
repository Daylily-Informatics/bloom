"""Resolve an OWY claim through Dewey's scoped, read-only revision API."""

import json
import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from daylily_tapdb.revisions import RevisionConflict

from bloom_lims.config import get_settings

PREFIXES_SETTING = "BLOOM_DEWEY_OWY_REVISION_PREFIXES_JSON"
REVISION_MARKER = "__owy_revision_"
ORDINARY_ROOT = re.compile(
    r"s3://[a-z0-9][a-z0-9.-]*/basecalls/(?P<lab>[A-Za-z0-9_.-]+)/"
    r"[A-Za-z0-9_.-]+/(?P<instrument>[A-Za-z0-9_.-]+)/"
)
RUNS_SETTING = "BLOOM_DEWEY_OWY_REVISION_RUNS_JSON"
RUN_URI = re.compile(
    r"s3://[a-z0-9][a-z0-9.-]*/basecalls/testing/[A-Za-z0-9_.-]+/"
    r"TESTING-(?P<platform>ONT|ILMN|ULTIMA)/[0-9]{4}/(?P<run>[A-Za-z0-9_.-]+)/"
)


class RevisionReaderUnavailable(RuntimeError):
    """The original operation can be retried when the reader is available."""


class TestingReader(Enum):
    """Testing instruments and their exact OWY platform labels."""

    ONT = ("TESTING-ONT", "ont")
    ILMN = ("TESTING-ILMN", "illumina")
    ULTIMA = ("TESTING-ULTIMA", "ultima")

    def __init__(self, instrument_id, run_type):
        self.instrument_id = instrument_id
        self.run_type = run_type


@dataclass(frozen=True)
class RunReader:
    instrument: TestingReader
    tenant_id: str
    token_file: Path
    uri: str
    run_name: str
    copying: bool


@dataclass(frozen=True)
class OrdinaryReader:
    platform: str
    instrument_id: str
    run_type: str
    tenant_id: str
    token_file: Path
    uri: str
    run_name: str
    local_namespace: str | None
    local_root: str | None
    copying: bool


def _unique_fields(items):
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError("Duplicate OWY reader field")
    return fields


def _run_readers(raw: str, *, copying: bool) -> dict[str, RunReader]:
    """Only explicitly enrolled testing runs can resolve a revision."""
    try:
        configured = json.loads(raw, object_pairs_hook=_unique_fields)
        if not isinstance(configured, dict) or not configured:
            raise ValueError
        readers = {}
        paths = set()
        for uri, entry in configured.items():
            match = RUN_URI.fullmatch(uri)
            if (
                not match
                or {".", ".."}.intersection(uri.split("/"))
                or not isinstance(entry, dict)
                or set(entry) != {"platform", "tenant_id", "token_file"}
                or not all(isinstance(v, str) for v in entry.values())
                or entry["platform"] != match["platform"]
            ):
                raise ValueError
            path = Path(entry["token_file"])
            tenant = UUID(entry["tenant_id"])
            if (
                not tenant.int
                or str(tenant) != entry["tenant_id"]
                or not path.is_absolute()
                or str(path) != entry["token_file"]
                or ".." in path.parts
                or not str(path).isprintable()
                or path in paths
            ):
                raise ValueError
            paths.add(path)
            readers[uri] = RunReader(
                TestingReader[match["platform"]],
                str(tenant),
                path,
                uri,
                match["run"],
                copying,
            )
        return readers
    except ValueError:
        raise RevisionReaderUnavailable(
            f"Configure exact, distinct testing run readers in {RUNS_SETTING}"
        ) from None


def reader_for_run(instrument: TestingReader, tenant_id, observed, *, target_uri=None):
    """Select once from the native observation and the recorded copy target."""
    if RUNS_SETTING not in os.environ:
        raise RevisionReaderUnavailable(
            f"Configure the explicit testing run map in {RUNS_SETTING}"
        )
    uri = observed.get("storage_uri") if target_uri is None else target_uri
    grant = _run_readers(os.environ[RUNS_SETTING], copying=target_uri is not None).get(
        uri
    )
    if (
        grant is None
        or grant.instrument is not instrument
        or grant.tenant_id != str(tenant_id)
        or grant.run_name != observed.get("run_name")
    ):
        raise PermissionError("No Dewey reader for this OWY run in the active tenant")
    return grant


def _ordinary_s3_parent(uri, platform, run_name, dataset_revision):
    """Return the exact S3 parent of an OWY run or digest-bound ILMN generation."""
    parent, _, directory = uri.removesuffix("/").rpartition("/")
    if (
        not uri.endswith("/")
        or REVISION_MARKER in run_name
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", run_name)
    ):
        raise PermissionError("Invalid ordinary OWY run or destination")
    if directory != run_name and not (
        platform == "ILMN"
        and isinstance(dataset_revision, str)
        and re.fullmatch(r"[0-9a-f]{64}", dataset_revision)
        and directory == f"{run_name}{REVISION_MARKER}{dataset_revision}"
    ):
        raise PermissionError(
            "The OWY destination is outside this observed run and revision"
        )
    return parent


def ordinary_reader(
    platform, identifier, tenant_id, observed, *, uri, dataset_revision, copying
):
    """Bind one registered dataset to the original physical instrument, year and run."""
    selected = None
    paths = set()
    run_name = observed["run_name"]
    if not isinstance(dataset_revision, str) or not dataset_revision:
        raise RevisionConflict("Supply the observed OWY dataset revision")
    parent = _ordinary_s3_parent(
        observed["storage_uri"], platform, run_name, observed["dataset_revision"]
    )
    if _ordinary_s3_parent(uri, platform, run_name, dataset_revision) != parent:
        raise PermissionError(
            "The OWY destination must preserve the original instrument and year"
        )
    try:
        bindings = json.loads(
            os.environ[PREFIXES_SETTING], object_pairs_hook=_unique_fields
        )
        if not isinstance(bindings, dict) or not bindings:
            raise ValueError
        for root, entry in bindings.items():
            match = ORDINARY_ROOT.fullmatch(root)
            if (
                not match
                or match["lab"].lower() == "testing"
                or {".", ".."}.intersection(root.split("/"))
                or match["instrument"].startswith("TESTING-")
                or not isinstance(entry, dict)
                or set(entry)
                != {
                    "platform",
                    "tenant_id",
                    "token_file",
                    "instrument_id",
                    "local_namespace",
                    "local_root",
                }
                or entry["instrument_id"] != match["instrument"]
            ):
                raise ValueError
            expected_type = TestingReader[entry["platform"]].run_type
            tenant, path = UUID(entry["tenant_id"]), Path(entry["token_file"])
            namespace, local = entry["local_namespace"], entry["local_root"]
            if (
                not tenant.int
                or str(tenant) != entry["tenant_id"]
                or not path.is_absolute()
                or str(path) != entry["token_file"]
                or ".." in path.parts
                or not str(path).isprintable()
                or path in paths
                or (local is None) != (namespace is None)
            ):
                raise ValueError
            if local is not None and (
                not isinstance(namespace, str)
                or not namespace
                or namespace != namespace.strip()
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*:/(?:[^/]+/)+", local)
                or not local.isprintable()
                or {".", ".."}.intersection(local.split("/"))
            ):
                raise ValueError
            paths.add(path)
            if not parent.startswith(root):
                continue
            if (
                selected is not None
                or not re.fullmatch(r"[0-9]{4}", parent[len(root) :])
                or tenant != tenant_id
                or entry["platform"] != platform
                or entry["instrument_id"] != identifier
                or expected_type != observed["run_type"]
                or copying
                and local is None
            ):
                raise PermissionError(
                    "The ordinary revision reader does not cover this run and tenant"
                )
            selected = OrdinaryReader(
                platform,
                identifier,
                expected_type,
                str(tenant),
                path,
                uri,
                run_name,
                namespace,
                local,
                copying,
            )
    except (ValueError, KeyError, TypeError, AttributeError):
        raise RevisionReaderUnavailable(
            f"Configure enrolled instrument readers in {PREFIXES_SETTING}"
        ) from None
    if selected is None:
        raise PermissionError(
            "No ordinary revision reader for this run in the active tenant"
        )
    return selected


def _ordinary_revision(data, grant, transferred_uri, dataset_revision):
    manifest = data.get("manifest")
    if (
        data.get("processing_context")
        != {"platform": grant.platform, "purpose": "sequencing_qc"}
        or not isinstance(manifest, dict)
        or manifest.get("source_system") != "offwithyou"
        or manifest.get("run_type") != grant.run_type
        or manifest.get("run_name") != grant.run_name
        or manifest.get("instrument_id") != grant.instrument_id
        or "data_use" in manifest
        or "result_input_eligible" in manifest
        or not dataset_revision
        or manifest.get("dataset_revision") != dataset_revision
    ):
        raise RevisionConflict(
            "Dewey did not register the selected ordinary OWY dataset and instrument"
        )
    uri = data.get("storage_uri")
    if grant.copying and transferred_uri is None:
        if (
            data.get("backend") != "local"
            or data.get("namespace") != grant.local_namespace
            or "destination_uri" in manifest
            or not grant.local_root
            or uri != f"{grant.local_root}{grant.run_name}/"
        ):
            raise RevisionConflict(
                "The local Dewey revision is outside the enrolled source namespace"
            )
    elif (
        data.get("backend") != "s3"
        or data.get("namespace") is not None
        or uri != grant.uri
        or manifest.get("destination_uri") != grant.uri
    ):
        raise RevisionConflict(
            "The S3 revision is outside the enrolled OWY destination"
        )


def _credential(reader: RunReader | OrdinaryReader) -> str:
    path = reader.token_file
    if not path.is_absolute():
        raise RevisionReaderUnavailable("Configure the dedicated Dewey revision reader")
    try:
        value = path.read_text(encoding="ascii").removesuffix("\n")
    except (OSError, UnicodeError):
        raise RevisionReaderUnavailable(
            "Dewey revision credential unavailable"
        ) from None
    if not re.fullmatch(r"dewey_owy_[A-Za-z0-9_-]+", value):
        raise RevisionReaderUnavailable("Invalid Dewey revision credential")
    return value


def resolve_revision(
    pair,
    tenant_id,
    *,
    reader: RunReader | OrdinaryReader,
    transferred_uri=None,
    dataset_revision=None,
):
    """Use the owner's pair for new lineage. No artifact or general service token."""
    if pair["target_tenant_id"] != str(tenant_id):
        raise PermissionError("A Dewey revision in the active tenant is required")
    if reader.tenant_id != str(tenant_id) or (
        transferred_uri is not None and transferred_uri != reader.uri
    ):
        raise PermissionError("The Dewey reader belongs to another transfer or tenant")
    revision = pair["target_euid"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", revision):
        raise ValueError("Supply one Dewey revision identifier")
    config = get_settings().dewey
    try:
        origin = urlsplit(config.base_url)
        port = origin.port
    except ValueError:
        raise RevisionReaderUnavailable("Configure the Dewey HTTPS origin") from None
    if (
        origin.scheme != "https"
        or port == 0
        or not origin.hostname
        or origin.username is not None
        or origin.password is not None
        or origin.path not in ("", "/")
        or origin.query
        or origin.fragment
    ):
        raise RevisionReaderUnavailable("Configure the Dewey HTTPS origin")
    try:
        with httpx.Client(
            base_url=config.base_url,
            timeout=config.timeout_seconds,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = client.get(
                f"/api/v1/prefix-revisions/{revision}",
                headers={
                    "Authorization": f"Bearer {_credential(reader)}",
                    **(
                        {"X-DAYLILY-Service-ID": "bloom"}
                        if isinstance(reader, OrdinaryReader)
                        else {}
                    ),
                },
            )
            if response.status_code in (403, 404):
                raise PermissionError("Dewey revision unavailable in this scope")
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise RevisionReaderUnavailable("Dewey revision lookup failed") from None
    if not isinstance(data, dict) or data.get("kind") != "prefix_revision":
        raise RevisionReaderUnavailable("Expected a Dewey prefix revision")
    if isinstance(reader, OrdinaryReader):
        _ordinary_revision(data, reader, transferred_uri, dataset_revision)
    else:
        instrument = reader.instrument
        context = data.get("processing_context")
        manifest = data.get("manifest")
        if not (
            isinstance(context, dict)
            and context.get("platform") == instrument.name
            and context.get("purpose") == "sequencing_qc"
            and context.get("data_use") == "testing"
            and context.get("result_input_eligible") is False
            and isinstance(manifest, dict)
            and manifest.get("instrument_id") == instrument.instrument_id
            and manifest.get("run_type") == instrument.run_type
        ):
            raise RevisionConflict(
                "The Dewey revision must be testing QC data for the observed instrument"
            )
        uri = data.get("storage_uri")
        # Dewey owns local host/namespace authorization. The observed run stays
        # the same when OWY binds the source and the separate S3 revision.
        local = (
            data.get("backend") == "local"
            and data.get("namespace")
            and isinstance(uri, str)
            and uri.endswith(f"/{reader.run_name}/")
        )
        s3 = data.get("backend") == "s3" and uri == reader.uri
        source_copy = reader.copying and transferred_uri is None
        if manifest.get("run_name") != reader.run_name or not (
            local if source_copy else s3
        ):
            raise RevisionConflict("The Dewey revision belongs to a different OWY run")
    owner = {
        "prefix_euid": data.get("prefix_euid"),
        "prefix_euid_spec_version": data.get("prefix_euid_spec_version"),
        "target_euid": data.get("revision_euid"),
        "target_euid_spec_version": data.get("euid_spec_version"),
        "target_tenant_id": data.get("tenant_id"),
    }
    if owner != pair:
        raise RevisionConflict(
            "Dewey does not bind this prefix and revision in the active tenant"
        )
    return owner
