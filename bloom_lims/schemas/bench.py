"""Typed operator and Plan requests for Bloom physical bench work."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from bloom_lims.schemas.index_stock import StockPlate
from bloom_lims.schemas.labware import (
    Action,
    DeweyEvidence,
    PhysicalIdentifier,
    Position,
    Quantity,
    StrictModel,
)

Stage = Literal[
    "extraction", "quant", "library_prep", "gdna_storage", "biospecimen_exit"
]
Platform = Literal["ILMN", "ONT", "ULTIMA"]
Origin = Literal[
    "plan",
    "research",
    "deviation",
    "atlas_receiving",
    "atlas_verification",
    "bench_disposition",
]
State = Literal[
    "ready",
    "claimed",
    "completed",
    "cancelled",
    "abandoned",
    "awaiting_measurement",
    "stored",
    "retrieved",
    "exhausted",
]


class BenchItemRequest(Action):
    work_key: str = Field(min_length=1, max_length=380)
    origin: Literal["plan", "research", "deviation", "atlas_receiving"]
    stage: Literal["extraction", "quant", "library_prep"]
    platform: Platform | None = None
    source_material_euid: str = Field(min_length=1)
    source_receipt_euid: str | None = None
    biospecimen_euid: str | None = None
    plan_id: str | None = None
    atlas_test_euid: str | None = None
    atlas_verification_euid: str | None = None
    atlas_commercial_signed_review_euid: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    input_requirement_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=180,
        exclude_if=lambda value: value is None,
    )
    atlas_test_tenant_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    verified_input_holder_euid: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    reason: str | None = None


class SourceLocation(StrictModel):
    holder_euid: str
    placement_lineage_euid: str
    position_lineage_euid: str | None


class BenchItemAction(Action):
    item_euid: str = Field(min_length=1)


class BenchQuantInput(BenchItemAction):
    quant_file: DeweyEvidence
    plate_euid: str = Field(min_length=1)
    position_column: str = Field(min_length=1)
    value_column: str = Field(min_length=1)
    well_euid_column: str | None = None
    gdna_euid_column: str | None = None
    unit: str = Field(min_length=1)
    supersedes_input_receipt_euid: str | None = None


class BenchTubeQuantInput(BenchItemAction):
    quant_file: DeweyEvidence
    tube_euid: str = Field(min_length=1)
    tube_euid_column: str = Field(min_length=1)
    gdna_euid_column: str = Field(min_length=1)
    value_column: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    supersedes_input_receipt_euid: str | None = None


class BenchClaim(BenchItemAction):
    expected_location: SourceLocation
    queue_assignment_euid: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )


class BenchRelease(BenchItemAction):
    claim_euid: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class BenchCompletion(BenchItemAction):
    bench_operation_key: str = Field(min_length=1)
    eluate_operation_key: str | None = None


class BenchTransfer(BenchItemAction):
    claim_euid: str = Field(min_length=1)
    consumed_quantity: Quantity | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    destination_holder_euid: str = Field(min_length=1)
    eluate_holder_euid: str | None = None
    reagent_well_euid: str | None = None
    stock_plate: StockPlate | None = None
    stock_well: str | None = Field(default=None, min_length=1)


class DestinationAssignment(Position):
    item_euid: str = Field(min_length=1)


class AtlasOwnerIdentity(StrictModel):
    issuer: Literal["atlas"]
    euid: str = Field(min_length=1)


class BloomOwnerIdentity(StrictModel):
    issuer: Literal["bloom"]
    euid: str = Field(min_length=1)


class VerifiedMaterialIdentity(StrictModel):
    """The identity fields of Atlas's eligible verified-material export."""

    contract: Literal["atlas.four-product.verified-material/1"]
    tenant_id: str = Field(min_length=1)
    order_type: Literal["RESEARCH"]
    verification: AtlasOwnerIdentity
    order: AtlasOwnerIdentity
    test: AtlasOwnerIdentity
    tube: BloomOwnerIdentity
    biospecimen: BloomOwnerIdentity


class VerificationAttestation(Action):
    context_euid: str = Field(min_length=1)
    material: VerifiedMaterialIdentity
    owner_evidence: DeweyEvidence


class BenchPickSheet(StrictModel):
    item_euids: list[str] = Field(min_length=1)
    destination_plate_euid: str | None = None
    assignments: list[DestinationAssignment] = Field(default_factory=list)


BatchStage = Literal["extraction", "quant", "library_prep"]


class QueueDefinition(Action):
    """One immutable worklist. An omitted restriction matches all values."""

    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    stage: BatchStage
    platform: Platform | None = None
    origin: Origin | None = None
    qc_state: Literal["pass", "fail", "unseen", "ambiguous"] | None = None

    @model_validator(mode="after")
    def compatible(self):
        if self.platform and self.stage != "library_prep":
            raise ValueError(
                "Only library preparation can restrict a queue by platform"
            )
        if self.stage == "library_prep" and self.qc_state not in {None, "pass"}:
            raise ValueError("Library preparation requires passing material")
        return self


class RetireQueue(Action):
    queue_euid: str = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class QueueSelection(BenchItemAction):
    action: Literal["select", "reassign", "withdraw"]
    expected_event_euid: str | None = Field(min_length=1)
    queue_euid: str | None = Field(default=None, min_length=1)
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")
    workflow_task_id: str | None = Field(default=None, max_length=250, pattern=r"^\S+$")

    @model_validator(mode="after")
    def explicit_choice(self):
        if (self.action == "withdraw") != (self.queue_euid is None):
            raise ValueError("Only selection and reassignment name a destination queue")
        if self.action in {"reassign", "withdraw"} and not self.expected_event_euid:
            raise ValueError("Identify the current assignment before changing it")
        return self


class BenchScan(StrictModel):
    stage: BatchStage
    scanned_euid: str | None = Field(default=None, min_length=1)
    scanned_identifier: PhysicalIdentifier | None = None
    platform: Platform | None = None
    state: State | None = None

    @model_validator(mode="after")
    def one_identifier(self):
        if bool(self.scanned_euid) == bool(self.scanned_identifier):
            raise ValueError(
                "Scan a Bloom EUID or one issuer-qualified physical identifier"
            )
        return self


class RecordBenchScan(Action, BenchScan):
    observed_at: AwareDatetime


class BenchBatch(Action):
    """An intended roster. Membership alone never records a physical action."""

    stage: BatchStage
    station: str = Field(min_length=1, pattern=r"\S")
    item_euids: list[str] = Field(min_length=1, max_length=384)
    expected_assignments: dict[str, str | None] = Field(
        default_factory=dict,
        exclude_if=lambda value: not value,
        description="Queue receipt displayed for a pick, or null for a visibly unassigned item",
    )
    scan_receipts: dict[str, str] = Field(
        default_factory=dict,
        exclude_if=lambda value: not value,
        description="Optional scan receipt EUID for each explicitly selected bench item",
    )

    @model_validator(mode="after")
    def distinct_members(self):
        if len(set(self.item_euids)) != len(self.item_euids):
            raise ValueError("A roster can list each bench item only once")
        if self.scan_receipts.keys() - set(self.item_euids):
            raise ValueError("Associate a scan only with a selected bench item")
        if self.expected_assignments.keys() - set(self.item_euids):
            raise ValueError("Only roster members may supply queue assignments")
        return self


class BenchBatchEvent(BenchItemAction):
    batch_euid: str = Field(min_length=1)
    workflow_task_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=250,
        pattern=r"^\S+$",
        description="Native task ID observed in Ekman, required only for use in an Ekman hold or release",
        exclude_if=lambda value: value is None,
    )
    observation: Literal[
        "held", "released", "skipped", "processed", "mismatch", "ambiguous"
    ]
    observed_at: AwareDatetime
    observed_identifier: str = Field(min_length=1, pattern=r"\S")
    reason: str = Field(min_length=1, pattern=r"\S")
    completion_receipt_euid: str | None = Field(default=None, min_length=1)
    supersedes_event_euid: str | None = Field(default=None, min_length=1)
    scan_receipt_euid: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def observed_completion(self):
        if (self.observation == "processed") != bool(self.completion_receipt_euid):
            raise ValueError("Only processed observations require a completion receipt")
        return self
