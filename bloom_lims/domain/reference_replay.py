"""Attach separately authorized archived reference data to a TESTING library."""

from bloom_lims.domain.atlas_verification_reference import (
    ORDER_TEST_KIND,
    attach_verification,
    commercial_review_for_item,
    require_order_test_kind,
)
from bloom_lims.domain.labware import LabwareService, properties


class ReferenceReplayService(LabwareService):
    supported_operations = LabwareService.supported_operations | {
        "record_reference_replay_input"
    }

    def record_reference_replay_input(self, request):
        intent = self._require(request["intent_receipt_euid"])
        payload = properties(intent)
        snapshot = payload.get("result") or {}
        if (
            payload.get("state") != "complete"
            or payload.get("command", {}).get("method") != "record_pool_scope"
        ):
            raise ValueError("Choose a completed pre-run pool scope")
        library = self._require(request["library_euid"])
        if (
            library.type != "library"
            or properties(library).get("operational_use") != "TESTING"
        ):
            raise ValueError(
                "Reference replay is limited to explicitly designated TESTING libraries"
            )
        membership = [
            m for m in snapshot.get("members", []) if m["library_euid"] == library.euid
        ]
        if len(membership) != 1 or membership[0]["lineage_issues"]:
            raise ValueError(
                "The TESTING library needs unambiguous native membership and specimen ancestry"
            )
        tube = self._require(request["source_tube_euid"])
        material = self._require(request["source_material_euid"])
        branches = {
            (
                p["specimen_holder_euid"],
                p.get("specimen_euid") or p.get("input_material_euid"),
            )
            for p in membership[0]["specimens"]
        }
        if branches != {(tube.euid, material.euid)}:
            raise ValueError(
                "The selected reference material and tube must match the library's original source"
            )
        sources = {source["run_identifier"]: source for source in request["sources"]}
        files = request["files"]
        if len(sources) != len(request["sources"]):
            raise ValueError("Name each contributing historical run once")
        used_sources = set()
        file_keys = set()
        eligible_file_count = sum(item["use"] == "analysis_input" for item in files)
        if not eligible_file_count:
            raise ValueError(
                "At least one archived file must be authorized as an analysis input"
            )
        for item in files:
            artifact = item["artifact"]
            target_tenant = artifact["target_tenant_id"]
            if target_tenant is not None and str(target_tenant) != str(self.tenant_id):
                raise PermissionError("A source file belongs to another Dewey tenant")
            if (
                artifact["object_kind"] != "file"
                or artifact["target_euid"] in file_keys
            ):
                raise ValueError(
                    "Each listed evidence file must be a distinct Dewey file"
                )
            file_keys.add(artifact["target_euid"])
            used_sources.update(item["run_identifiers"])
        if used_sources != set(sources):
            raise ValueError(
                "The file entries must identify every named source and only those sources"
            )
        if request["file_manifest"]["target_euid"] == request["mapping"]["target_euid"]:
            raise ValueError(
                "Provide separate file evidence and the explicit donor-to-Test authorization"
            )

        require_order_test_kind(self, request["atlas_test_euid"])
        assertion = {
            "source_euid": self.receipt.euid,
            "assertion_authority": "bloom.reference-replay/v1",
            "source_evidence": request["mapping"]["target_euid"]
            + "@"
            + request["mapping"]["revision"],
        }
        for name in ("mapping", "file_manifest"):
            self._dewey_evidence(
                self.receipt, request[name], "historical_replay_" + name
            )
        tenant = request["file_set_tenant_id"]
        if tenant is not None and str(tenant) != str(self.tenant_id):
            raise PermissionError("The file set belongs to another Dewey tenant")
        self.attach_reference(
            {
                **assertion,
                "service_id": "dewey",
                "object_kind": "set",
                "target_tenant_id": tenant,
                "target_euid": request["file_set_euid"],
                "relationship_type": "historical_file_set",
            }
        )
        for key, kind, relation in [
            ("atlas_order_euid", "order", "research_replay_order"),
            ("atlas_test_euid", ORDER_TEST_KIND, "research_replay_test"),
        ]:
            self.attach_reference(
                {
                    **assertion,
                    "service_id": "atlas",
                    "target_tenant_id": str(self.tenant_id),
                    "target_euid": request[key],
                    "object_kind": kind,
                    "relationship_type": relation,
                }
            )
        signed_review = None
        if request.get("commercial_bench_item_euid"):
            anchor, signed_review = commercial_review_for_item(
                self,
                request["commercial_bench_item_euid"],
                test_euid=request["atlas_test_euid"],
                verification=request["atlas_verification_euid"],
                biospecimen_euid=material.euid,
            )
            self._edge(anchor, self.receipt, "reference_replay_bench_item")
        attach_verification(
            self,
            {
                **assertion,
                "service_id": "atlas",
                "target_tenant_id": str(self.tenant_id),
                "target_euid": request["atlas_verification_euid"],
                "relationship_type": "research_replay_accessioning_verification",
            },
            test_euid=request["atlas_test_euid"],
            biospecimen_euid=material.euid,
            commercial_signed_review=signed_review,
        )
        self.attach_identifier_reference(
            {
                **assertion,
                "namespace": "nist.giab",
                "kind": "reference_material",
                "value": request["reference_name"],
                "canonical_uri": None,
                "relationship_type": "historical_reference_donor",
            }
        )
        recorded_identifiers = set()
        for source in sources.values():
            self._source_references(
                source, snapshot["platform"], assertion, recorded_identifiers
            )
        self._edge(intent, self.receipt, "reference_replay_intent")
        self._edge(library, self.receipt, "reference_replay_library")
        self._edge(tube, self.receipt, "reference_replay_pilot_tube")
        self._edge(material, self.receipt, "reference_replay_pilot_material")
        result = {
            key: request[key]
            for key in (
                "intent_receipt_euid",
                "library_euid",
                "source_tube_euid",
                "source_material_euid",
                "reference_name",
                "atlas_order_euid",
                "atlas_test_euid",
                "atlas_verification_euid",
                "mapping",
                "file_manifest",
                "file_set_euid",
            )
        }
        if signed_review is not None:
            result.update(
                commercial_bench_item_euid=anchor.euid,
                atlas_commercial_signed_review_euid=signed_review,
            )
        return {
            **result,
            "contract": "bloom.reference-replay-input/v1",
            "status": "reference_replay_authorized",
            "platform": snapshot["platform"],
            "source_count": len(sources),
            "file_count": len(files),
            "eligible_file_count": eligible_file_count,
            "physical_continuity_claimed": False,
        }

    def _source_references(self, source, platform, assertion, recorded_identifiers):
        field_types = [
            ("run", "data", "sequencing-run"),
            ("instrument", "equipment", "sequencer"),
            ("carrier", "container", "flowcell"),
        ]
        owned = {}
        for name, category, kind in field_types:
            identifier = source[name + "_identifier"]
            euid = source["owner_" + name + "_euid"]
            claim = (source["authority"], name, identifier)
            if identifier and claim not in recorded_identifiers:
                self.attach_identifier_reference(
                    {
                        **assertion,
                        "namespace": source["authority"],
                        "kind": name,
                        "value": identifier,
                        "canonical_uri": None,
                        "relationship_type": "historical_" + name + "_identifier",
                    }
                )
                recorded_identifiers.add(claim)
            if euid:
                obj = self._require(euid)
                if (
                    not identifier
                    or (obj.category, obj.type, properties(obj).get("platform"))
                    != (category, kind, platform)
                    or properties(obj).get("operational_use") == "TESTING"
                ):
                    raise ValueError(
                        "A supplied historical owner needs the corresponding actual platform and identifier"
                    )
                if name == "run":
                    recorded = properties(obj)
                    if (
                        recorded.get("registration_kind") != "observed-dataset"
                        or recorded.get("run_name") != identifier
                        or any(
                            properties(edge.parent_instance).get("operational_use")
                            == "TESTING"
                            for edge in self._lineages_to_child(obj, "run_sequencer")
                        )
                    ):
                        raise ValueError(
                            "A historical owner run must match its actual provider observation"
                        )
                owned[name] = obj
                self._link_once(obj, self.receipt, "historical_provider_" + name)
        if "run" in owned:
            for name, relation in [
                ("carrier", "run_flowcell"),
                ("instrument", "run_sequencer"),
            ]:
                if name in owned and owned[name].uid not in {
                    e.parent_instance_uid
                    for e in self._lineages_to_child(owned["run"], relation)
                }:
                    raise ValueError(
                        "The claimed historical hardware is outside its owning run's lineage"
                    )
