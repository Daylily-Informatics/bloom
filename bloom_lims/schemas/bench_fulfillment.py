"""Order-linked picks and operator-owned disposition requests."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from bloom_lims.schemas.bench import BenchItemAction, Platform, SourceLocation
from bloom_lims.schemas.labware import (
    Action,
    DeweyEvidence,
    PhysicalIdentifier,
    Position,
    Quantity,
    StrictModel,
    WorkflowPlan,
)


class DisposalRulePin(StrictModel):
    key: str = Field(min_length=1)
    revision: str = Field(min_length=1)


class MethodPin(StrictModel):
    key: str = Field(min_length=1)
    revision: str = Field(min_length=1)


class RunChronology(Action):
    observed_run_euid: str = Field(min_length=1)
    sequenced_at: AwareDatetime
    evidence: DeweyEvidence
    expected_previous_receipt_euid: str | None = Field(min_length=1)


class LibraryViability(Action):
    library_euid: str = Field(min_length=1)
    observed_run_euid: str = Field(min_length=1)
    observed_receipt_euid: str = Field(min_length=1)
    chronology_receipt_euid: str = Field(min_length=1)
    assessed_at: AwareDatetime
    method: MethodPin
    state: Literal["usable", "unusable", "exhausted", "pending"]
    evidence: DeweyEvidence
    expected_previous_receipt_euid: str | None = Field(min_length=1)


class VerifiedPick(Action):
    stage: Literal["extraction", "quant"]
    atlas_test_tenant_id: UUID
    atlas_review_tenant_id: UUID
    atlas_test_euid: str = Field(min_length=1)
    atlas_verification_euid: str = Field(min_length=1)
    atlas_commercial_signed_review_euid: str = Field(min_length=1)
    source_material_euid: str = Field(min_length=1)
    verified_input_holder_euid: str = Field(min_length=1)
    input_requirement_key: str = Field(min_length=1, max_length=180)
    method: MethodPin | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    destruction_rule: DisposalRulePin | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    required_platforms: list[Platform] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def unique_platforms(self):
        if len(set(self.required_platforms)) != len(self.required_platforms):
            raise ValueError("Each required platform may be selected once")
        return self


class HeldPortion(VerifiedPick):
    method: MethodPin
    disposition_euid: str = Field(min_length=1)
    disposition_spec_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    disposition_revision: str = Field(min_length=1)


class CancelPick(BenchItemAction):
    disposition: Literal["cancelled", "abandoned"]
    reason: str = Field(min_length=1, max_length=1000)


class AdoptPlan(Action):
    intent_euid: str = Field(min_length=1)
    plan_id: str = Field(min_length=1, max_length=300)
    workflow_plan: WorkflowPlan | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def matching_plan(self):
        if self.workflow_plan and self.workflow_plan.euid != self.plan_id:
            raise ValueError("The adopted Plan must be the specified Ekman Plan")
        return self


class MeasurePortion(Action):
    portion_euid: str = Field(min_length=1)
    quantity: Quantity
    expected_measurement_euid: str | None
    method: str = Field(min_length=1, max_length=500)


class ChooseSource(BenchItemAction):
    role: Literal["primary", "reserve"]
    expected_selection_revision: int = Field(ge=0)


class PromoteSource(BenchItemAction):
    expected_selection_revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=1000)
    failed_attempt_euid: str = Field(min_length=1)
    primary_measurement_euid: str = Field(min_length=1)
    required: Quantity


class StorageRack(Action):
    rack_euid: str = Field(min_length=1)


class StorePortion(BenchItemAction):
    tube_euid: str = Field(min_length=1)
    rack_euid: str = Field(min_length=1)
    position: Position
    expected_source_location: SourceLocation
    expected_tube_placement_euid: str | None
    measurement_euid: str = Field(min_length=1)


class RetrievePortion(BenchItemAction):
    tube_euid: str = Field(min_length=1)
    rack_euid: str = Field(min_length=1)
    position: Position
    expected_tube_placement_euid: str = Field(min_length=1)
    destination_rack_euid: str = Field(min_length=1)
    destination_position: Position
    reason: str = Field(min_length=1)


class ExitTube(BenchItemAction):
    scanned_tube_euid: str | None = Field(default=None, min_length=1)
    scanned_identifier: PhysicalIdentifier | None = None
    disposition: Literal["stored", "transferred", "destroyed"]
    destination: str | None = Field(default=None, min_length=1)
    reason: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def scan_and_destination(self):
        if bool(self.scanned_tube_euid) == bool(self.scanned_identifier):
            raise ValueError(
                "Scan the Bloom EUID or one issuer-qualified printed identifier"
            )
        if (
            self.disposition in {"stored", "transferred"}
            and not (self.destination or "").strip()
        ):
            raise ValueError("Record the storage or transfer destination")
        return self


class DestructionDecision(Action):
    """Latest attributable general/Test decision on this physical Tube."""

    tube_euid: str = Field(min_length=1)
    scope: Literal["general", "test"]
    intent_euid: str | None = Field(default=None, min_length=1)
    rule_key: str = Field(min_length=1)
    rule_revision: str = Field(min_length=1)
    outcome: Literal["allow", "deny", "pending"]
    evidence: DeweyEvidence
    expected_previous_euid: str | None
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def targeted(self):
        if (self.scope == "test") != bool(self.intent_euid):
            raise ValueError("A Test-specific decision must name its Bloom fulfillment")
        if self.expires_at is not None and self.expires_at.tzinfo is None:
            raise ValueError("Decision validity needs an explicit timezone")
        return self


class ReworkRequest(BenchItemAction):
    expected_selection_revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=1000)
    failed_work_item_euid: str = Field(min_length=1)
    evidence: DeweyEvidence
