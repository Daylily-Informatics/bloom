"""OWY transfer attempts and immutable Dewey prefix revision bindings."""

from __future__ import annotations

from copy import deepcopy
from uuid import UUID

from daylily_tapdb.euid import binding_spec_version
from daylily_tapdb.external_references import (
    ExternalReferenceService,
    TapDBObjectTarget,
)
from daylily_tapdb.factory import IdentityClaimOutcome, IdentityScope
from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records

from bloom_lims.domain.labware import (
    OWY_ASSERTION,
    WORKSET_MEMBERSHIP,
    LabwareService,
    properties,
)
from bloom_lims.integrations.dewey_revisions import (
    TestingReader,
    ordinary_reader,
    reader_for_run,
    resolve_revision,
)

TRANSFER = "data/seq-data-xfer/owy/1.0"
TRANSITIONS = {
    "started": {"copying", "copy_succeeded", "failed"},
    "copying": {"copying", "copy_succeeded", "failed"},
    "copy_succeeded": {"registered"},
    "failed": set(),
    "registered": set(),
}


def _bindings(service, obj, role):
    """Each binding is a pair of typed assertions on the same native object."""
    refs = ExternalReferenceService(service.session)
    matched = {}
    cursor = None
    while True:
        page = refs.list_for_source(
            obj, assertion_authority=OWY_ASSERTION, cursor=cursor
        )
        for item in page["items"]:
            key = item["relationship_type"]
            if key not in {f"{role}_prefix", f"{role}_revision"}:
                continue
            expected = "prefix_revision" if key.endswith("_revision") else "prefix"
            if (
                key in matched
                or item.get("target_service_id") != "dewey"
                or item.get("target_object_kind") != expected
                or item.get("target_tenant_id") not in (None, str(service.tenant_id))
            ):
                raise RevisionConflict("Invalid or ambiguous Dewey sequence binding")
            matched[key] = item
        cursor = page["page"]["next_cursor"]
        if cursor is None:
            break
    if not matched:
        return None
    prefix = matched.get(f"{role}_prefix")
    revision = matched.get(f"{role}_revision")
    if (
        not prefix
        or not revision
        or prefix.get("target_tenant_id") != revision.get("target_tenant_id")
    ):
        raise RevisionConflict("Incomplete Dewey prefix and revision pair")
    return dict(
        prefix_euid=prefix["target_object_euid"],
        prefix_euid_spec_version=prefix["target_euid_spec_version"],
        target_euid=revision["target_object_euid"],
        target_euid_spec_version=revision["target_euid_spec_version"],
        target_tenant_id=revision.get("target_tenant_id"),
    )


def _produced(service, run, *, direct_only=False):
    for edge in service._lineages_from_parent(run, "produced"):
        receipt = edge.child_instance
        if receipt.is_deleted:
            continue
        if (
            direct_only
            and properties(receipt).get("command", {}).get("method")
            != "register_output"
        ):
            # A copy's local input remains in history, never a direct S3 arrival.
            continue
        pair = _bindings(service, receipt, "source")
        if pair is None:
            raise RevisionConflict("The run output has no active Dewey revision")
        yield pair, receipt


def _available(pair, transfer=None):
    return {
        "dewey_prefix_euid": pair["prefix_euid"],
        "dewey_prefix_euid_spec_version": pair["prefix_euid_spec_version"],
        "dewey_prefix_revision_euid": pair["target_euid"],
        "dewey_euid_spec_version": pair["target_euid_spec_version"],
        "dewey_tenant_id": pair["target_tenant_id"],
        "transfer_euid": transfer.euid if transfer else None,
        "transfer_euid_spec_version": binding_spec_version(transfer.euid_spec_version)
        if transfer
        else None,
    }


def available_prefix_revisions(service, run):
    """Project only native produced or registered revisions, never a planned URI."""
    outputs = [
        _available(pair) for pair, _ in _produced(service, run, direct_only=True)
    ]
    for edge in service._lineages_from_parent(run, "has_transfer"):
        transfer = edge.child_instance
        if transfer.is_deleted or properties(transfer).get("state") != "registered":
            continue
        pair = _bindings(service, transfer, "transferred")
        if pair is None:
            raise RevisionConflict(
                "Registered transfer has no active transferred revision"
            )
        outputs.append(_available(pair, transfer))
    return outputs


def validate_transition(current, report):
    if report["attempt_key"] != current["attempt_key"]:
        raise RevisionConflict("This attempt key belongs to another transfer")
    if report["sequence"] != current["sequence"] + 1:
        raise RevisionConflict(
            "Submit the next report in sequence or replay the original operation key"
        )
    if report["state"] not in TRANSITIONS[current["state"]]:
        raise RevisionConflict(
            f"Invalid transition from {current['state']} to {report['state']}"
        )


class SequenceTransferService(LabwareService):
    supported_operations = {"register_output", "begin_transfer", "report_transfer"}

    def _run(self, euid):
        run = self._require(euid)
        if (
            (run.category, run.type, run.version) != ("data", "sequencing-run", "2.1")
            or run.subtype not in {"ilmn", "ont", "ultima"}
            or properties(run).get("registration_kind") != "observed-dataset"
        ):
            raise ValueError("Supply an observed sequencing run, not a planned run")
        return run

    def _observed_dataset_uri(self, run, dataset_revision, target_uri):
        """The run retains the first observation. Later datasets have their own receipts."""
        observed = properties(run)
        uris = set()
        if observed["dataset_revision"] == dataset_revision:
            uris.add(observed["storage_uri"])
        if target_uri not in uris:
            for edge in self._lineages_to_child(run, "observed_output"):
                receipt = edge.parent_instance
                if receipt.is_deleted:
                    continue
                data = properties(receipt)
                command = data["command"]
                if (
                    data["state"] != "complete"
                    or command["method"] != "register_observed_run"
                ):
                    continue
                request = command["request"]
                if (
                    request["dataset_revision"] == dataset_revision
                    and request["physical_run_key"] == observed["physical_run_key"]
                    and request["source_system"] == observed["source_system"]
                    and request["name"] == observed["run_name"]
                    and request["run_type"] == observed["run_type"]
                    and request["platform"] == run.subtype.upper()
                ):
                    uris.add(request["storage_uri"])
        if target_uri is not None and target_uri in uris:
            return target_uri
        if target_uri is None and len(uris) == 1:
            return uris.pop()
        raise RevisionConflict(
            "The dataset revision requires an exact observation on this physical run"
        )

    def _revision_reader(self, run, *, transfer=None, dataset_revision=None):
        """Select a single grant from the observed run's native instrument edge."""
        parents = self._lineages_to_child(run, "run_sequencer")
        if len(parents) != 1:
            raise PermissionError("The OWY run requires exactly one sequencer")
        instrument = self._require(parents[0].parent_instance.euid)
        observed = properties(run)
        identifier = properties(instrument)
        reader = TestingReader.__members__.get(run.subtype.upper())
        if not (
            reader is not None
            and observed.get("source_system") == "offwithyou-seqnas-xfer"
            and observed.get("run_type") == reader.run_type
            and (
                instrument.category,
                instrument.type,
                instrument.subtype,
                instrument.version,
            )
            == ("equipment", "sequencer", run.subtype, "2.1")
            and identifier.get("identifier_source") == observed["source_system"]
        ):
            raise PermissionError(
                "The native instrument does not match the OWY platform and run type"
            )
        instrument_id = identifier.get("observed_identifier")
        target_uri = (
            properties(transfer)["target_uri"] if transfer is not None else None
        )
        if instrument_id != reader.instrument_id:
            if not instrument_id or instrument_id.startswith("TESTING-"):
                raise PermissionError("Unrecognized OWY instrument identity")
            return ordinary_reader(
                reader.name,
                instrument_id,
                self.tenant_id,
                observed,
                uri=self._observed_dataset_uri(run, dataset_revision, target_uri),
                dataset_revision=dataset_revision,
                copying=transfer is not None,
            )
        return reader_for_run(reader, self.tenant_id, observed, target_uri=target_uri)

    def _bind_pair(self, obj, role, pair):
        tenant = (
            UUID(pair["target_tenant_id"])
            if pair["target_tenant_id"] is not None
            else None
        )
        if tenant is not None and tenant != self.tenant_id:
            raise PermissionError("The Dewey revision belongs to a different tenant")
        for key, suffix, kind in (
            ("prefix", "prefix", "prefix"),
            ("target", "revision", "prefix_revision"),
        ):
            target = TapDBObjectTarget(
                target_service_id="dewey",
                target_tenant_id=tenant,
                target_object_kind=kind,
                target_object_euid=pair[f"{key}_euid"],
                target_euid_spec_version=pair[f"{key}_euid_spec_version"],
            )
            self._record_reference(
                {
                    "source_euid": obj.euid,
                    "relationship_type": f"{role}_{suffix}",
                    "assertion_authority": OWY_ASSERTION,
                },
                target,
            )

    def _produce(
        self, run, revision, *, dataset_revision, transfer=None, already_bound=False
    ):
        # A registration receipt groups the prefix and revision in the DAG.
        # Never pair independent prefix and revision lists by their sort order.
        outputs = _produced(self, run, direct_only=transfer is None)
        existing = next(
            (
                (pair, receipt)
                for pair, receipt in outputs
                if pair["target_euid"] == revision["target_euid"]
            ),
            None,
        )
        if existing is not None:
            pair, receipt = existing
            evidence = properties(receipt)["command"]["request"]["evidence"]
            if pair != revision or evidence.get("dataset_revision") != dataset_revision:
                raise RevisionConflict(
                    "The revision belongs to a different Dewey binding or dataset"
                )
            if transfer is None or already_bound:
                return pair
        elif already_bound:
            raise RevisionConflict(
                "The transfer source has no active output on this run"
            )
        # A new copy must bind its own destination's grant even when reusing a source.
        owner = resolve_revision(
            revision,
            self.tenant_id,
            reader=self._revision_reader(
                run, transfer=transfer, dataset_revision=dataset_revision
            ),
            dataset_revision=dataset_revision,
        )
        if existing is None:
            self._bind_pair(self.receipt, "source", owner)
            self._edge(run, self.receipt, "produced")
        return owner

    def register_output(self, request):
        run = self._run(request["run_euid"])
        lock_records(self.session, [run])
        self._produce(
            run,
            request["source_revision"],
            dataset_revision=request["evidence"].get("dataset_revision"),
        )
        return {
            "run_euid": run.euid,
            "run_euid_spec_version": binding_spec_version(run.euid_spec_version),
            **_available(request["source_revision"]),
        }

    def _source(self, run, transfer, revision, dataset_revision):
        previous = _bindings(self, transfer, "source")
        if previous is not None and previous != revision:
            raise RevisionConflict(
                "Cannot change the source revision on an existing attempt"
            )
        owner = self._produce(
            run,
            revision,
            transfer=transfer,
            dataset_revision=dataset_revision,
            already_bound=previous is not None,
        )
        if previous is None:
            self._bind_pair(transfer, "source", owner)

    def _result(self, run, transfer, *, source=None, transferred=None):
        data = properties(transfer)
        return {
            "transfer_euid": transfer.euid,
            "transfer_euid_spec_version": binding_spec_version(
                transfer.euid_spec_version
            ),
            "run_euid": run.euid,
            "run_euid_spec_version": binding_spec_version(run.euid_spec_version),
            "attempt_key": data["attempt_key"],
            "sequence": data["sequence"],
            "state": data["state"],
            "target_uri": data["target_uri"],
            "source_revision": source,
            "transferred_revision": transferred,
        }

    def begin_transfer(self, request):
        run = self._run(request["run_euid"])
        attempt = request["attempt_key"]
        lock_records(self.session, [run])
        claim = self.factory.claim_instance_by_identity(
            self.session,
            template_code=TRANSFER,
            name=f"OWY transfer {attempt}",
            identity_key=f"bloom.seq-data-xfer/v1:owy:{attempt}",
            scope=IdentityScope.TENANT,
            tenant_id=self.tenant_id,
            properties={
                "state": "started",
                "sequence": 0,
                "attempt_key": attempt,
                "target_uri": request["target_uri"],
            },
            command_evidence={"producer": "owy", "attempt_key": attempt},
            create_children=False,
        )
        transfer = claim.instance
        if claim.outcome == IdentityClaimOutcome.EXISTING:
            parents = self._lineages_to_child(transfer, "has_transfer")
            source = _bindings(self, transfer, "source")
            if (
                transfer.is_deleted
                or len(parents) != 1
                or parents[0].parent_instance_uid != run.uid
                or properties(transfer)["target_uri"] != request["target_uri"]
                or (
                    request.get("source_revision") is not None
                    and source != request["source_revision"]
                )
            ):
                raise RevisionConflict(
                    "This transfer attempt has a different run, target or source"
                )
            if request.get("source_revision") is not None:
                self._produce(
                    run,
                    source,
                    transfer=transfer,
                    dataset_revision=request["evidence"].get("dataset_revision"),
                    already_bound=True,
                )
            return self._result(
                run,
                transfer,
                source=source,
                transferred=_bindings(self, transfer, "transferred"),
            )
        self.created_objects.append(transfer)
        if self.workset is not None:
            self._edge(self.workset, transfer, WORKSET_MEMBERSHIP)
        self._edge(run, transfer, "has_transfer")
        if request.get("source_revision") is not None:
            self._source(
                run,
                transfer,
                request["source_revision"],
                request["evidence"].get("dataset_revision"),
            )
        return self._result(run, transfer, source=request.get("source_revision"))

    def report_transfer(self, request):
        transfer = self._require(request["transfer_euid"])
        if (
            transfer.category,
            transfer.type,
            transfer.subtype,
            transfer.version,
        ) != tuple(TRANSFER.split("/")):
            raise ValueError("Supply an OWY transfer attempt")
        parents = self._lineages_to_child(transfer, "has_transfer")
        if len(parents) != 1:
            raise RevisionConflict(
                "The transfer must belong to exactly one observed run"
            )
        run = self._run(parents[0].parent_instance.euid)
        lock_records(self.session, [run, transfer])
        validate_transition(properties(transfer), request)
        dataset_revision = request["evidence"].get("dataset_revision")
        source = request.get("source_revision")
        if source is not None:
            self._source(run, transfer, source, dataset_revision)
        if request["state"] == "registered":
            # Use the original native report, including attempts copied before this release.
            reports = [
                properties(edge.child_instance)["command"]["request"]
                for edge in self._lineages_from_parent(transfer, "transfer_report")
            ]
            completed = [row for row in reports if row["state"] == "copy_succeeded"]
            if (
                len(completed) != 1
                or completed[0]["evidence"].get("dataset_revision") != dataset_revision
            ):
                raise RevisionConflict(
                    "The registered dataset differs from the completed copy"
                )
            source = _bindings(self, transfer, "source")
            if not source or source != completed[0]["source_revision"]:
                raise RevisionConflict(
                    "The original copy has no matching active source revision"
                )
            owner = resolve_revision(
                request["transferred_revision"],
                self.tenant_id,
                reader=self._revision_reader(
                    run, transfer=transfer, dataset_revision=dataset_revision
                ),
                transferred_uri=properties(transfer)["target_uri"],
                dataset_revision=dataset_revision,
            )
            self._bind_pair(transfer, "transferred", owner)
        self._edge(transfer, self.receipt, "transfer_report")
        payload = deepcopy(transfer.json_addl)
        payload["properties"].update(
            sequence=request["sequence"], state=request["state"]
        )
        apply_guarded_fields(
            self.session,
            transfer,
            {"json_addl": payload},
            expected_revision=transfer.record_revision,
        )
        return self._result(
            run,
            transfer,
            source=source,
            transferred=request.get("transferred_revision"),
        )
