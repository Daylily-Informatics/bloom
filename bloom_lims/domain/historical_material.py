"""Represent documented historical materials separately from present-day bench work."""

import re
from pathlib import PurePosixPath

from daylily_tapdb.factory import IdentityClaimOutcome, IdentityScope

from bloom_lims.domain.labware import LabwareService, identity, properties

CONTRACT = "bloom.historical-material-chain/v1"
GDNA = "material/sample/gdna/2.1"
READ_FILENAME = re.compile(
    r"(?P<sample>.+_S\d+)_(?P<lane>L\d{3})_R(?P<mate>[12])_(?P<chunk>\d+)\.fastq(?:\.gz)?"
)


def _historical_read_lanes(pairs):
    """Preserve the actual paired filenames which establish each BCLConvert lane."""
    lanes = {}
    for pair in pairs:
        first = PurePosixPath(pair["read_1"])
        second = PurePosixPath(pair["read_2"])
        read1 = READ_FILENAME.fullmatch(first.name)
        read2 = READ_FILENAME.fullmatch(second.name)
        if not read1 or not read2 or read1["mate"] != "1" or read2["mate"] != "2":
            raise ValueError("Each archived pair requires a BCLConvert R1 and R2 path")
        if first.parent != second.parent or any(
            read1[key] != read2[key] for key in ("sample", "lane", "chunk")
        ):
            raise ValueError(
                "Paired BCLConvert files must describe the same sample, lane and chunk"
            )
        lane = read1["lane"]
        entry = lanes.setdefault(lane, {"LANEID": lane, "pairs": []})
        if pair in entry["pairs"]:
            raise ValueError("The archived BCLConvert pair was supplied twice")
        entry["pairs"].append(pair)
    return lanes


class HistoricalMaterialService(LabwareService):
    supported_operations = LabwareService.supported_operations | {
        "record_historical_material_chain"
    }

    def _archive_owner(self, request, role, template_code, row, dayoa):
        original = row["original_identifier"]
        source = request["original_issuer"]
        identity_key = f"{CONTRACT}:{source}:{role}:{original}"
        claim = self.factory.claim_instance_by_identity(
            self.session,
            template_code=template_code,
            identity_key=identity_key,
            name=f"{request['reference_name']} historical {role} ({original})",
            scope=IdentityScope.TENANT,
            tenant_id=self.tenant_id,
            create_children=False,
            properties={
                "registration_kind": "historical-controller-observation",
                "operational_use": "HISTORICAL_REFERENCE",
                "recorded_role": role,
                "reference_name": request["reference_name"],
                "dayoa": dayoa,
            },
            command_evidence={
                "contract": CONTRACT,
                "issuer": source,
                "role": role,
                "identifier": original,
            },
        )
        obj = claim.instance
        if claim.outcome == IdentityClaimOutcome.EXISTING:
            if properties(obj).get("dayoa") != dayoa:
                raise ValueError(
                    "The original material already has different recorded scalars; resolve the source revision"
                )
            return obj
        self.created_objects.append(obj)
        doc = request["source_document"]
        evidence = (
            doc["target_euid"] + "@" + doc["revision"] + " " + request["source_locator"]
        )
        self.attach_identifier_reference(
            {
                "source_euid": obj.euid,
                "namespace": source,
                "kind": role + "_euid",
                "value": original,
                "canonical_uri": None,
                "relationship_type": "historical_source_identifier",
                "assertion_authority": CONTRACT,
                "source_evidence": evidence,
            }
        )
        self._dewey_evidence(obj, doc, "historical_controller_source")
        if role == "specimen":
            self.attach_reference(
                {
                    "source_euid": obj.euid,
                    "service_id": "atlas",
                    "target_tenant_id": str(self.tenant_id),
                    "target_euid": request["pilot_subject_euid"],
                    "object_kind": "subject",
                    "relationship_type": "research_replay_subject",
                    "assertion_authority": CONTRACT,
                    "source_evidence": evidence,
                }
            )
        return obj

    def record_historical_material_chain(self, request):
        document = request["source_document"]
        if document["object_kind"] != "file" or (
            document["target_tenant_id"] is not None
            and str(document["target_tenant_id"]) != str(self.tenant_id)
        ):
            raise ValueError(
                "Select the versioned historical source document in the authorized scope"
            )
        specimen_row, sample_row, library_row = (
            request[k] for k in ("specimen", "sample", "library")
        )
        specimen = specimen_row["scalars"]
        sample = sample_row["scalars"]
        if (
            specimen.get("SPECIMEN_TYPE", "").lower() != "gdna"
            or sample.get("SAMPLE_TYPE", "").lower() != "gdna"
            or specimen.get("SPECIMEN_ID") != request["reference_name"]
            or sample.get("SPECIMEN_ID") != specimen["SPECIMEN_ID"]
            or not sample.get("SAMPLEID")
        ):
            raise ValueError(
                "The source must explicitly link the named GIAB gDNA specimen and its gDNA sample"
            )
        if library_row is None:
            if request["platform"] != "ULTIMA":
                raise ValueError(
                    "A non-native source requires the documented physical library"
                )
            library = None
        else:
            library = library_row["scalars"]
            if (
                not library.get("LIBRARY_ID")
                or library.get("SAMPLEID") != sample["SAMPLEID"]
            ):
                raise ValueError(
                    "The original library does not identify the submitted sample"
                )
        inputs = {}
        lanes = {}
        runs = []
        for entry in request["inputs"]:
            row = entry["scalars"]
            uid = row.get("SEQUENCING_INPUT_UID")
            if (
                not uid
                or uid in inputs
                or (library and row.get("LIBRARY_ID") != library["LIBRARY_ID"])
            ):
                raise ValueError(
                    "Specify each original sequencing-input row once for its original library"
                )
            if library is None and (
                row.get("SAMPLEID") != sample["SAMPLEID"] or row.get("LIBRARY_ID")
            ):
                raise ValueError(
                    "A native Ultima input must explicitly identify its sample"
                )
            run = self._require(entry["owner_run_euid"])
            recorded = properties(run)
            if (
                (run.category, run.type, recorded.get("platform"))
                != ("data", "sequencing-run", request["platform"])
                or recorded.get("run_type") != "historical-provider-evidence"
                or recorded.get("run_name") != entry["provider_run_identifier"]
            ):
                raise ValueError(
                    "Choose the separately recorded historical provider run for the original source"
                )
            if row.get("RUNID") != entry["provider_run_identifier"]:
                if not entry["source_alias_receipt_euid"]:
                    raise ValueError(
                        "An original run alias requires its native attribution receipt"
                    )
                alias = properties(self._require(entry["source_alias_receipt_euid"]))
                command = alias.get("command", {})
                target = command.get("request", {})
                if (
                    alias.get("state") != "complete"
                    or command.get("method") != "attach_identifier_reference"
                    or target.get("source_euid") != run.euid
                    or target.get("relationship_type")
                    != "legacy_reported_run_identifier"
                    or target.get("value") != row.get("RUNID")
                ):
                    raise ValueError(
                        "The original run alias is not recorded against this historical acquisition"
                    )
            inputs[uid] = row
            if entry["illumina_read_pairs"]:
                if request["platform"] != "ILMN" or row.get("LAYOUT") != "paired_fastq":
                    raise ValueError(
                        "Paired BCLConvert paths require an Illumina paired FASTQ input"
                    )
                lanes[uid] = _historical_read_lanes(entry["illumina_read_pairs"])
            runs.append((uid, run))
        historical_rows = [specimen, sample, *inputs.values()]
        if library is not None:
            historical_rows.append(library)
        for fields in historical_rows:
            if any(key.endswith("_EUID") for key in fields):
                raise ValueError(
                    "Supply original EUIDs through their typed identity and source relationships"
                )
        specimen_obj = self._archive_owner(
            request,
            "specimen",
            GDNA,
            specimen_row,
            {
                "specimen": specimen,
                "pilot_subject": {"SUBJECT_EUID": request["pilot_subject_euid"]},
            },
        )
        sample_data = {"sample": sample}
        if library is None:
            sample_data["sequencing_inputs"] = inputs
        sample_obj = self._archive_owner(
            request, "sample", GDNA, sample_row, sample_data
        )
        objects = {"specimen": specimen_obj, "sample": sample_obj}
        links = [(specimen_obj, sample_obj, "historical_specimen_sample")]
        input_owner = sample_obj
        relation = "historical_native_sequencing_input"
        if library is not None:
            library_data = {"library": library, "sequencing_inputs": inputs}
            if lanes:
                library_data["lanes"] = lanes
            library_obj = self._archive_owner(
                request,
                "library",
                f"material/library/{request['platform'].lower()}/2.1",
                library_row,
                library_data,
            )
            objects["library"] = input_owner = library_obj
            links.append((sample_obj, library_obj, "historical_sample_library"))
            relation = "historical_library_sequenced_in"
        edges = []
        seen = set()
        links.extend((input_owner, run, relation) for _, run in runs)
        for parent, child, relation_name in links:
            key = parent.euid, child.euid, relation_name
            if key not in seen:
                e = self._link_once(parent, child, relation_name)
                edges.append(
                    {
                        "parent_euid": parent.euid,
                        "child_euid": child.euid,
                        "relationship_type": relation_name,
                        "lineage_euid": e.euid,
                    }
                )
                seen.add(key)
        self._dewey_evidence(self.receipt, document, "historical_controller_source")
        return {
            "contract": CONTRACT,
            "status": "recorded_historical_material_chain",
            "reference_name": request["reference_name"],
            "platform": request["platform"],
            "owner_objects": {role: identity(obj) for role, obj in objects.items()},
            "owner_lineage": edges,
            "sequencing_inputs": {uid: run.euid for uid, run in runs},
            "source_document": document,
            "pilot_subject_euid": request["pilot_subject_euid"],
            "new_physical_work_recorded": False,
        }
