"""Observed sequencer datasets without invented bench ancestry."""

from __future__ import annotations

import json

from daylily_tapdb.factory import IdentityClaimOutcome, IdentityScope
from daylily_tapdb.revisions import RevisionConflict, lock_records
from daylily_tapdb.services.object_operations import object_payload

from bloom_lims.domain.labware import WORKSET_MEMBERSHIP, LabwareService, properties
from bloom_lims.integrations.dewey_revisions import TestingReader

OBSERVED_RUN_CONTRACT = "bloom.observed-run/v2"
PLATFORM_SUBTYPES = {"ILMN": "ilmn", "ONT": "ont", "ULTIMA": "ultima"}


class ObservedRunService(LabwareService):
    supported_operations = LabwareService.supported_operations | {
        "register_observed_run",
        "declare_testing_instrument",
    }

    def _observed_object(
        self, supplied, *, platform, category, type_name, declared_properties=None
    ):
        code = f"{category}/{type_name}/{PLATFORM_SUBTYPES[platform]}/2.1"
        if supplied["euid"] is not None:
            obj = self._require(supplied["euid"])
            if (obj.category, obj.type, obj.subtype, obj.version) != tuple(
                code.split("/")
            ):
                raise ValueError(
                    f"Observed {type_name} requires the exact platform template {code}"
                )
            return obj
        template = self.template(code)
        if properties(template).get("platform") != platform:
            raise ValueError(
                "Observed object template platform does not match the request"
            )
        identifier = supplied["identifier"]
        evidence = {
            "contract": OBSERVED_RUN_CONTRACT,
            "template_code": code,
            "source_system": supplied["source_system"],
            "identifier": identifier,
        }
        claim = self.factory.claim_instance_by_identity(
            self.session,
            template_code=code,
            identity_key=f"bloom.observed-{type_name}/v2:{platform}:{supplied['source_system']}:{identifier}",
            name=supplied["name"],
            scope=IdentityScope.TENANT,
            tenant_id=self.tenant_id,
            properties={
                "platform": platform,
                "observed_identifier": identifier,
                "identifier_source": supplied["source_system"],
                **(declared_properties or {}),
            },
            command_evidence=evidence,
            create_children=False,
        )
        obj = claim.instance
        if claim.outcome != IdentityClaimOutcome.EXISTING:
            self.created_objects.append(obj)
            if self.workset is not None:
                self._edge(self.workset, obj, WORKSET_MEMBERSHIP)
        return obj

    def declare_testing_instrument(self, request):
        platform, source = request["platform"], request["source_system"]
        identifier = request["identifier"]
        if any(
            item.name == identifier
            for item in self.instances(
                f"equipment/sequencer/{PLATFORM_SUBTYPES[platform]}/2.1"
            )
        ):
            raise ValueError(
                "An instrument with this name exists; the existing record was left untouched"
            )
        supplied = {
            "euid": None,
            "identifier": identifier,
            "source_system": source,
            "name": identifier,
        }
        instrument = self._observed_object(
            supplied,
            platform=platform,
            category="equipment",
            type_name="sequencer",
            declared_properties={
                "operational_use": "TESTING",
                "labcode": request["labcode"],
            },
        )
        if instrument not in self.created_objects:
            raise ValueError(
                "This external instrument identifier is already claimed; the existing record was left untouched"
            )
        ref = self.attach_identifier_reference(
            {
                "source_euid": instrument.euid,
                "namespace": source,
                "kind": "instrument_id",
                "value": identifier,
                "canonical_uri": None,
                "relationship_type": "physical_identifier",
                "assertion_authority": "bloom.testing-instrument/v1",
                "source_evidence": self.operation_id,
            }
        )
        return {
            "instrument": object_payload(instrument, "instance"),
            "external_identifier": identifier,
            "labcode": request["labcode"],
            "identifier_reference_edge_euid": ref["reference_edge_euid"],
        }

    def register_observed_run(self, request):
        platform = request["platform"]
        code = f"data/sequencing-run/{PLATFORM_SUBTYPES[platform]}/2.1"
        instrument = (
            self._observed_object(
                request["instrument"],
                platform=platform,
                category="equipment",
                type_name="sequencer",
            )
            if request["instrument"] is not None
            else None
        )
        # Resolve both supplied identifiers and existing sequencer EUIDs before
        # claiming a physical key whose run type cannot change on retry.
        if (
            instrument is not None
            and request["source_system"] == "offwithyou-seqnas-xfer"
        ):
            identity = properties(instrument)
            for reader in TestingReader:
                if identity.get("observed_identifier") == reader.instrument_id and (
                    identity.get("identifier_source") != request["source_system"]
                    or platform != reader.name
                    or request["run_type"] != reader.run_type
                ):
                    raise ValueError(
                        f"{reader.instrument_id} requires an OWY sequencer, "
                        f"platform {reader.name} and run_type {reader.run_type}"
                    )
        details = {
            "registration_kind": "observed-dataset",
            "source_system": request["source_system"],
            "run_name": request["name"],
            "run_type": request["run_type"],
            "storage_uri": request["storage_uri"],
            "dataset_revision": request["dataset_revision"],
            "source_fingerprint": request["source_fingerprint"],
            "registration_contract": OBSERVED_RUN_CONTRACT,
        }
        key = request.get("physical_run_key")
        if key is not None:
            details["physical_run_key"] = key
            natural_key = json.dumps(
                [request["source_system"], key],
                separators=(",", ":"),
                ensure_ascii=False,
            )
            claim = self.factory.claim_instance_by_identity(
                self.session,
                template_code=code,
                identity_key=f"bloom.physical-run/v1:{natural_key}",
                name=request["name"],
                scope=IdentityScope.TENANT,
                tenant_id=self.tenant_id,
                properties=details,
                command_evidence={
                    "source_system": request["source_system"],
                    "physical_run_key": key,
                },
                create_children=False,
            )
            run = claim.instance
            if run.is_deleted or properties(run)["run_type"] != request["run_type"]:
                raise RevisionConflict(
                    "The physical run is retired or its run type differs"
                )
            if claim.outcome == IdentityClaimOutcome.EXISTING:
                self._edge(self.receipt, run, "observed_output")
            else:
                self.created_objects.append(run)
            if self.workset is not None:
                self._link_once(self.workset, run, WORKSET_MEMBERSHIP)
        else:
            run = self._make(code, request["name"], details)
        flowcells = [
            self._observed_object(
                item, platform=platform, category="container", type_name="flowcell"
            )
            for item in request["flowcells"]
        ]
        if len({obj.uid for obj in flowcells}) != len(flowcells):
            raise ValueError("An observed run must not repeat a flowcell")
        pool = (
            self._require(request["pool_material_euid"])
            if request["pool_material_euid"] is not None
            else None
        )
        if pool is not None and (
            (pool.category, pool.type) != ("material", "pool")
            or properties(pool).get("platform") != platform
        ):
            raise ValueError(
                "An optional observed pool must be a real pool of the same platform"
            )
        parents = [obj for obj in [instrument, pool, *flowcells] if obj is not None]
        lock_records(self.session, [run, *parents])
        if pool is not None:
            from bloom_lims.domain.forecast_scope import check_observed_hardware

            check_observed_hardware(self, [pool], flowcells, instrument)
        if instrument is not None:
            if any(
                edge.parent_instance_uid != instrument.uid
                for edge in self._lineages_to_child(run, "run_sequencer")
            ):
                raise RevisionConflict(
                    "This physical run already belongs to another sequencer"
                )
            self._link_once(instrument, run, "run_sequencer")
        for flowcell in flowcells:
            self._link_once(flowcell, run, "run_flowcell")
            if pool is not None:
                self._link_once(pool, flowcell, "flowcell_pool")
        if pool is not None:
            self._link_once(pool, run, "run_pool")
        references = [
            self.attach_reference({"source_euid": run.euid, **item})
            for item in request["references"]
        ]
        if request.get("owy_state"):
            state_uri = request["owy_state"]["uri"]
            self.attach_identifier_reference(
                {
                    "source_euid": run.euid,
                    "namespace": "owy",
                    "kind": "transfer-state-object",
                    "value": state_uri,
                    "canonical_uri": state_uri,
                    "relationship_type": "owy_transfer_state",
                    "assertion_authority": "owy.observed-run/v1",
                    "source_evidence": self.operation_id,
                }
            )
        return {
            "contract": OBSERVED_RUN_CONTRACT,
            "run": object_payload(run, "instance"),
            **({"owy_state": request["owy_state"]} if request.get("owy_state") else {}),
            "instrument": object_payload(instrument, "instance")
            if instrument is not None
            else None,
            "flowcells": [object_payload(obj, "instance") for obj in flowcells],
            "pool": object_payload(pool, "instance") if pool is not None else None,
            "references": references,
            "unresolved_relationships": [
                kind
                for kind, present in (
                    ("run_sequencer", instrument is not None),
                    ("run_flowcell", bool(flowcells)),
                    ("run_pool", pool is not None),
                )
                if not present
            ],
        }
