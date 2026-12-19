"""Published, strict request contracts for native Bloom labware operations."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from bloom_lims.domain.labware_catalog import GENERIC_TUBE


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkflowPlan(StrictModel):
    """Ekman identity and the immutable published workflow revision it started."""

    service: Literal["ekman"]
    object_kind: Literal["plan"]
    tenant_id: UUID
    euid: str = Field(min_length=1)
    target_euid_spec_version: str = Field(min_length=1)
    revision: str = Field(min_length=1)


class Action(StrictModel):
    # Use the owner's exact EUID as the key when an operation carries distinct
    # external targets inline. Do not infer a version from an identifier.
    euid_spec_versions: dict[str, str] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    operation_key: str = Field(min_length=1, max_length=450)
    operation: str = Field(min_length=1)
    workset_euid: str | None = None


class PoolWorkScope(StrictModel):
    # Omitted ordinary defaults keep existing native command identities replayable.
    work_scope: Literal["ordinary", "pilot-exercise"] = Field(
        default="ordinary", exclude_if=lambda value: value == "ordinary"
    )
    pilot_workset_euid: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def explicit_pilot_workset(self):
        if (self.work_scope == "pilot-exercise") != bool(self.pilot_workset_euid):
            raise ValueError(
                "A pilot exercise must name exactly one nominated pilot workset"
            )
        if (
            self.pilot_workset_euid
            and hasattr(self, "workset_euid")
            and self.workset_euid != self.pilot_workset_euid
        ):
            raise ValueError(
                "The native command workset must match the selected pilot workset"
            )
        return self


class ObjectRequest(Action):
    template_code: str = Field(
        pattern=r"^[a-z0-9_-]+/[a-z0-9_-]+/[a-z0-9_-]+/[0-9.]+/?$"
    )
    name: str = Field(min_length=1)
    properties: dict[str, Any] = Field(default_factory=dict)


class ObjectBatch(StrictModel):
    # Parse each native command separately. An invalid row must not hide
    # successful receipts for the other labware rows.
    rows: list[dict[str, Any]] = Field(
        min_length=1, description="Each row is an independent ObjectRequest"
    )


class ReceivingWell(StrictModel):
    row: str = Field(pattern=r"^[A-H]$")
    column: str = Field(pattern=r"^(0[1-9]|1[0-2])$")
    name: str = Field(min_length=1, max_length=255)


class ReceivingPlateRequest(Action):
    name: str = Field(min_length=1, max_length=255)
    wells: list[ReceivingWell] = Field(min_length=1, max_length=96)

    @model_validator(mode="after")
    def distinct_addresses(self):
        if len({(well.row, well.column) for well in self.wells}) != len(self.wells):
            raise ValueError("A receiving plate can contain one input per well")
        return self


class ReceivingPlateQuantHandoff(Action):
    receiving_operation_key: str = Field(min_length=1, max_length=450)
    plate_euid: str = Field(min_length=1)


class ReceivingPlateDisposition(Action):
    receiving_operation_key: str = Field(min_length=1, max_length=450)
    plate_euid: str | None = Field(default=None, min_length=1)
    disposition: Literal["accepted", "failed"]
    reason: str = Field(min_length=1, max_length=2000)
    atlas_commit_failed: bool = False


class ReceivingTubeDisposition(StrictModel):
    operation: Literal["receiving_tube_disposition"]
    operation_key: str = Field(min_length=1, max_length=450, pattern=r"\S")
    workset_euid: None = None
    tube_euid: str = Field(min_length=1, pattern=r"\S")
    action: Literal["hold", "release_hold", "refer_destruction"]
    reason: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    expected_revision: int = Field(strict=True, ge=0)


class ReferenceTarget(StrictModel):
    service_id: str = Field(min_length=1)
    target_euid: str = Field(min_length=1)
    target_euid_spec_version: str = Field(min_length=1)
    target_tenant_id: UUID | None
    object_kind: str = Field(min_length=1)
    relationship_type: str = Field(min_length=1)
    assertion_authority: str = Field(min_length=1)
    source_evidence: str = Field(min_length=1)


class MaterialRequest(ObjectRequest):
    holder_euid: str = Field(min_length=1)
    references: list[ReferenceTarget] = Field(default_factory=list)


class PhysicalIdentifier(StrictModel):
    namespace: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    value: str = Field(min_length=1)


class ReferenceRequest(Action, ReferenceTarget):
    source_euid: str = Field(min_length=1)


class ChangeTubeScanRequest(Action):
    source_euid: str = Field(min_length=1)
    source_lineage_euid: str = Field(min_length=1)
    destination_euid: str | None = Field(default=None, min_length=1)
    artifact_euid: str = Field(min_length=1)
    artifact_tenant_id: UUID | None
    artifact_euid_spec_version: str = Field(min_length=1)


class IdentifierReferenceRequest(Action):
    source_euid: str = Field(min_length=1)
    namespace: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    value: str = Field(min_length=1)
    canonical_uri: str | None = None
    relationship_type: str = Field(min_length=1)
    assertion_authority: str = Field(min_length=1)
    source_evidence: str = Field(min_length=1)


class CollectionTubeRequest(Action):
    tube_template_code: str = GENERIC_TUBE
    name: str = Field(min_length=1)
    content: Literal["blood", "saliva", "buccal", "gdna", "plasma", "ffpe"] | None = (
        None
    )
    properties: dict[str, Any] = Field(default_factory=dict)
    tube_written_details: dict[str, Any] = Field(default_factory=dict)
    material_properties: dict[str, Any] = Field(default_factory=dict)
    references: list[ReferenceTarget] = Field(default_factory=list)
    identifiers: list[PhysicalIdentifier] = Field(default_factory=list)


class Quantity(StrictModel):
    value: float = Field(ge=0, allow_inf_nan=False)
    unit: Literal["ng", "uL"]


class PreviewQuantity(Quantity):
    basis: Literal["object", "address"]


class ObjectBatchPreview(ObjectBatch):
    planned_quantity: PreviewQuantity | None = None
    label_copies: int | None = Field(
        default=None,
        ge=1,
        le=20,
        description="Copies per object for a separate print job",
    )


class TransferRequest(Action, PoolWorkScope):
    consumed_quantity: Quantity | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    source_holder_euids: list[str] = Field(min_length=1)
    destination_holder_euid: str = Field(min_length=1)
    material_template_code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    kind: Literal["transfer", "extraction", "library", "pooling"]
    properties: dict[str, Any] = Field(default_factory=dict)
    reextracts_failed_quant_euid: str | None = Field(default=None, min_length=1)
    bench_item_euid: str | None = Field(default=None, min_length=1)
    bench_claim_euid: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    proposal_euid: str | None = Field(default=None, min_length=1)
    decision_receipt_euid: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def exact_bench_assignment(self):
        if (self.bench_item_euid is None) != (self.bench_claim_euid is None):
            raise ValueError("Select both the bench item and its assignment receipt")
        return self


class Position(StrictModel):
    row: str
    column: str | int


class PlacementRequest(Action):
    tube_euid: str = Field(min_length=1)
    rack_euid: str = Field(min_length=1)
    position: Position | None = None
    expected_current_placement_euid: str | None


class IndexRequest(Action):
    library_well_euid: str = Field(min_length=1)
    reagent_well_euid: str = Field(min_length=1)


class PoolScope(StrictModel):
    demux_scope: str = Field(
        min_length=1,
        description="Operator's scope within which indexes must distinguish libraries",
    )
    pool_material_euids: list[str] = Field(min_length=1)
    excluded_library_euids: list[str] = Field(default_factory=list)


class DeweyEvidence(StrictModel):
    target_euid: str = Field(min_length=1)
    target_euid_spec_version: str = Field(min_length=1)
    target_tenant_id: UUID | None = Field(
        description="The tenant returned by Dewey; null identifies its global registry"
    )
    object_kind: str = Field(min_length=1)
    revision: str = Field(
        min_length=1, description="Exact file or prefix revision issued by Dewey"
    )


class RunSheetMember(StrictModel):
    row_key: str = Field(
        min_length=1,
        description="Sample_ID or corresponding stable member label on the operator sheet",
    )
    library_euid: str = Field(
        min_length=1,
        description="Explicit bench assignment of this row to its physical library",
    )
    sequencing_index: dict[str, str]


class RecordPoolScope(Action):
    proposal_euid: str | None = Field(default=None, min_length=1)
    decision_receipt_euid: str | None = Field(default=None, min_length=1)
    scope: PoolScope
    approved_sheet: DeweyEvidence
    sheet_rows: list[RunSheetMember] = Field(min_length=1)
    supersedes_receipt_euid: str | None = Field(default=None, min_length=1)


class MemberFile(StrictModel):
    artifact: DeweyEvidence
    kind: Literal["read_1", "read_2", "aligned_cram", "cram_index", "aligned_bam"]
    scope: Literal["single_library", "registered_subset"]
    subset_of: DeweyEvidence | None = None
    pair_id: str | None = Field(default=None, min_length=1)
    lane: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def file_scope(self):
        if self.artifact.object_kind != "file":
            raise ValueError("Use a registered Dewey file for each member role")
        if (self.scope == "registered_subset") != (self.subset_of is not None):
            raise ValueError("A registered subset must identify its mixed source file")
        if self.subset_of and (
            self.subset_of.object_kind != "file"
            or self.subset_of.target_euid == self.artifact.target_euid
        ):
            raise ValueError(
                "Select a distinct registered subset of the mixed source file"
            )
        return self


class ObservedLibraryFiles(StrictModel):
    purpose: Literal[
        "production", "screening", "positive_control", "negative_control", "blank"
    ]
    prefix_revision_euid: str = Field(min_length=1)
    transfer_euid: str | None = Field(min_length=1)
    file_set_euid: str = Field(min_length=1)
    file_set_tenant_id: UUID | None
    file_set_euid_spec_version: str = Field(min_length=1)
    files: list[MemberFile] = Field(min_length=1)


class DemultiplexedMember(StrictModel):
    row_key: str = Field(
        min_length=1,
        description="Row or member key from the independent demultiplexing output",
    )
    sheet_member_key: str = Field(
        min_length=1, description="Actual instrument-reported sample or member label"
    )
    sequencing_index: dict[str, str] = Field(
        description="Instrument-reported index components in the approved sheet orientation"
    )
    dataset: DeweyEvidence
    file_membership: ObservedLibraryFiles | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Explicit instrument or producer assignment for this processing revision",
    )
    replay_library_euid: str | None = Field(
        default=None,
        min_length=1,
        description="Pilot library explicitly assigned by the historical replay mapping",
    )


class ReconcilePoolScope(Action):
    intent_receipt_euid: str = Field(min_length=1)
    observed_run_euid: str = Field(min_length=1)
    demux_scope: str = Field(min_length=1)
    mode: Literal["observed", "historical_replay"]
    planned_run_euid: str | None = Field(default=None, min_length=1)
    observed_instrument_euid: str = Field(min_length=1)
    observed_carrier_euid: str = Field(min_length=1)
    actual_sheet: DeweyEvidence
    actual_sheet_rows: list[RunSheetMember] | None = None
    demux_output: DeweyEvidence
    replay_mapping: DeweyEvidence | None = None
    source_reconciliation_receipt_euid: str | None = Field(
        default=None,
        min_length=1,
        exclude_if=lambda value: value is None,
        description="Original observed reconciliation for a mapped TESTING transfer",
    )
    rows: list[DemultiplexedMember]
    supersedes_receipt_euid: str | None = Field(default=None, min_length=1)


class HistoricalReplaySource(StrictModel):
    authority: str = Field(min_length=1)
    run_identifier: str = Field(min_length=1)
    instrument_identifier: str | None
    carrier_identifier: str | None
    owner_run_euid: str | None
    owner_instrument_euid: str | None
    owner_carrier_euid: str | None


class HistoricalReplayFile(StrictModel):
    role: str = Field(min_length=1)
    use: Literal["analysis_input", "supporting_evidence"]
    artifact: DeweyEvidence
    source_uri: str = Field(pattern=r"^s3://[^/]+/.+")
    content_identity: str = Field(min_length=1)
    run_identifiers: list[str] = Field(min_length=1)


class ReferenceReplayRequest(Action):
    intent_receipt_euid: str = Field(min_length=1)
    library_euid: str = Field(min_length=1)
    source_tube_euid: str = Field(min_length=1)
    source_material_euid: str = Field(min_length=1)
    reference_name: Literal[
        "HG001", "HG002", "HG003", "HG004", "HG005", "HG006", "HG007"
    ]
    atlas_order_euid: str = Field(min_length=1)
    atlas_test_euid: str = Field(min_length=1)
    atlas_verification_euid: str = Field(min_length=1)
    commercial_bench_item_euid: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    mapping: DeweyEvidence
    file_manifest: DeweyEvidence
    file_set_euid: str = Field(min_length=1)
    file_set_tenant_id: UUID | None
    sources: list[HistoricalReplaySource] = Field(min_length=1)
    files: list[HistoricalReplayFile] = Field(min_length=1)


class ArchivedMaterial(StrictModel):
    original_identifier: str = Field(min_length=1)
    scalars: dict[str, str]


class ArchivedIlluminaReadPair(StrictModel):
    read_1: str = Field(min_length=1)
    read_2: str = Field(min_length=1)


class ArchivedRunInput(StrictModel):
    owner_run_euid: str = Field(min_length=1)
    provider_run_identifier: str = Field(min_length=1)
    source_alias_receipt_euid: str | None = None
    scalars: dict[str, str]
    illumina_read_pairs: list[ArchivedIlluminaReadPair] = Field(default_factory=list)


class HistoricalMaterialChainRequest(Action):
    reference_name: Literal[
        "HG001", "HG002", "HG003", "HG004", "HG005", "HG006", "HG007"
    ]
    platform: Literal["ILMN", "ONT", "ULTIMA"]
    original_issuer: str = Field(min_length=1)
    source_document: DeweyEvidence
    source_locator: str = Field(min_length=1)
    pilot_subject_euid: str = Field(min_length=1)
    specimen: ArchivedMaterial
    sample: ArchivedMaterial
    library: ArchivedMaterial | None
    inputs: list[ArchivedRunInput] = Field(min_length=1)


class ReextractionResolutionRequest(Action):
    tube_euid: str = Field(min_length=1)
    failed_quant_euid: str = Field(min_length=1)
    passing_reextraction_quant_euid: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class QCMeasurement(BaseModel):
    model_config = ConfigDict(extra="allow")
    assay: str = Field(min_length=1, description="Exact measurement assay name")
    outcome: Literal["pass", "fail"]


class QuantMeasurement(QCMeasurement):
    value: float = Field(ge=0, allow_inf_nan=False)
    unit: str = Field(min_length=1)


class QuantCSVPreview(StrictModel):
    plate_euid: str = Field(min_length=1)
    csv_text: str = Field(
        min_length=1,
        description="Contents of the selected Dewey file revision for this read only",
    )
    position_column: str = Field(min_length=1)
    value_column: str = Field(min_length=1)
    well_euid_column: str | None = Field(default=None, min_length=1)
    gdna_euid_column: str | None = Field(default=None, min_length=1)
    unit: str = Field(min_length=1)


class QuantDecisionRequest(Action):
    well_euid: str = Field(min_length=1)
    gdna_material_euid: str = Field(min_length=1)
    plate_euid: str = Field(min_length=1)
    position: Position
    quant_file: DeweyEvidence
    row_key: str = Field(min_length=1)
    measurement: QuantMeasurement
    rule_release: str = Field(min_length=1)
    decision_ref: str = Field(min_length=1)


class TubeQuantCSVPreview(StrictModel):
    tube_euid: str = Field(min_length=1)
    gdna_material_euid: str = Field(min_length=1)
    csv_text: str = Field(min_length=1)
    tube_euid_column: str = Field(min_length=1)
    gdna_euid_column: str = Field(min_length=1)
    value_column: str = Field(min_length=1)
    unit: str = Field(min_length=1)


class TubeQuantDecisionRequest(Action):
    tube_euid: str = Field(min_length=1)
    gdna_material_euid: str = Field(min_length=1)
    quant_file: DeweyEvidence
    row_key: str = Field(min_length=1)
    measurement: QuantMeasurement
    rule_release: str = Field(min_length=1)
    decision_ref: str = Field(min_length=1)


class StoragePlacementRequest(Action):
    container_euid: str = Field(min_length=1)
    storage_euid: str = Field(min_length=1)
    expected_current_placement_euid: str | None


class QCRequest(Action):
    well_euid: str = Field(min_length=1)
    template_code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    measurement: QCMeasurement = Field(
        description="Assay and release outcome, plus actual measurement fields and units"
    )


class PoolCarrierLoad(StrictModel):
    pool_material_euid: str = Field(min_length=1)
    flowcell_euid: str = Field(min_length=1)


class RunRequest(Action, PoolWorkScope):
    pool_material_euid: str = Field(min_length=1)
    flowcell_euid: str = Field(min_length=1)
    sequencer_euid: str = Field(min_length=1)
    platform: Literal["ILMN", "ONT", "ULTIMA"]
    template_code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str | None = Field(
        default=None, description="Optional notes about this run"
    )
    demonstration: bool = Field(
        default=False, description="Request metadata carried by existing clients"
    )
    additional_loads: list[PoolCarrierLoad] = Field(
        default_factory=list,
        description="Additional explicit pool/carrier pairs for this run",
    )


class PropertiesRequest(Action):
    euid: str = Field(min_length=1)
    expected_revision: int = Field(ge=0)
    properties: dict[str, Any] = Field(default_factory=dict)
    clear_paths: list[str] = Field(default_factory=list)
    correction_reason: str = Field(min_length=1)
    name: str | None = Field(default=None, min_length=1)
    bstatus: str | None = Field(default=None, min_length=1)


class WorksetMembersRequest(Action):
    member_euids: list[str] = Field(min_length=1)
    target_workset_euid: str = Field(min_length=1)


class LineageSelector(StrictModel):
    parent_euid: str = Field(min_length=1)
    child_euid: str = Field(min_length=1)
    relationship_type: str = Field(min_length=1)


class OwnerSnapshotRequest(StrictModel):
    object_euids: list[str] = Field(min_length=1)
    lineage_selectors: list[LineageSelector] = Field(default_factory=list)
