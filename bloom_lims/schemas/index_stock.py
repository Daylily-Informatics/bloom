"""Contracts for index inventory, physical application and library pooling."""

from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from bloom_lims.schemas.labware import (
    Action,
    DeweyEvidence,
    PoolScope,
    PoolWorkScope,
    Quantity,
    StrictModel,
    WorkflowPlan,
)


class StockMap(StrictModel):
    platform: Literal["ILMN", "ONT", "ULTIMA"]
    profile: Literal["ilmn-dual", "ilmn-single-i7", "ont-barcode", "ultima-primary"]
    namespace: str = Field(min_length=1)
    catalog_name: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    format: Literal["csv", "tsv"]
    content: str = Field(min_length=1)
    source_file: DeweyEvidence | None = None


class PlateBarcode(StrictModel):
    namespace: str = Field(min_length=1)
    value: str = Field(min_length=1)


class StockPlate(StrictModel):
    euid: str | None = Field(default=None, min_length=1)
    namespace: str | None = Field(default=None, min_length=1)
    barcode: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def qualified(self):
        if self.euid and self.namespace is None and self.barcode is None:
            return self
        if self.euid is None and self.namespace and self.barcode:
            return self
        raise ValueError(
            "Scan one stock plate EUID, or enter its barcode and issuing namespace"
        )


class PlateSelection(StrictModel):
    plate: StockPlate


class StockCopy(StrictModel):
    name: str = Field(min_length=1)
    barcode: PlateBarcode | None = None


class StockCopies(Action):
    map_euid: str = Field(min_length=1)
    copies: list[StockCopy] = Field(min_length=1)
    preparation_plan: WorkflowPlan | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class StockAssignment(StrictModel):
    source_well: str = Field(min_length=1)
    library_well_euid: str = Field(min_length=1)


class ApplyStock(Action):
    stock_plate: StockPlate
    assignments: list[StockAssignment] = Field(min_length=1)


class ContributionAmount(Quantity):
    method: str = Field(min_length=1)
    method_revision: str = Field(min_length=1)


class PoolSelection(PoolWorkScope):
    platform: Literal["ILMN", "ONT", "ULTIMA"]
    name: str = Field(min_length=1)
    destination_tube_euid: str = Field(min_length=1)
    source_well_euids: list[str]
    prior_pool_euid: str | None = Field(default=None, min_length=1)
    expected_pool_revision: int | None = Field(default=None, ge=1)
    purpose: Literal["production", "ont_qc", "ont_production"] | None = None
    pooling_demand_euids: list[str] = Field(default_factory=list)
    pooling_claim_euids: dict[str, str] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    proposed_amounts: dict[str, ContributionAmount] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def prior_pair(self):
        if (self.prior_pool_euid is None) != (self.expected_pool_revision is None):
            raise ValueError(
                "A top-off needs both the existing pool and its observed revision"
            )
        if not self.source_well_euids and not self.prior_pool_euid:
            raise ValueError("A new pool needs at least one selected library well")
        if self.pooling_demand_euids and not self.purpose:
            raise ValueError("Select the purpose for these pooling requests")
        if self.purpose in {"ont_qc", "ont_production"} and self.platform != "ONT":
            raise ValueError("ONT screening and production work require ONT libraries")
        if len(self.pooling_demand_euids) != len(set(self.pooling_demand_euids)):
            raise ValueError("Select each pooling request once")
        if self.proposed_amounts.keys() - set(self.source_well_euids):
            raise ValueError("Proposed amounts must name selected source wells")
        return self


class RulePin(StrictModel):
    rule_key: str = Field(min_length=1)
    release: str = Field(min_length=1)
    profile_revision: str = Field(min_length=1)


LAB_POOL_RULE_SCOPE = "lab-approved"


class PoolPreview(PoolSelection):
    rule_pin: RulePin | None = None


class PoolProposal(Action, PoolSelection):
    origin: Literal["standalone", "ekman"]
    plan_id: str | None = Field(default=None, min_length=1)
    context_euid: str | None = Field(default=None, min_length=1)
    policy_scope: Literal["lab-approved"] = LAB_POOL_RULE_SCOPE
    rule_pin: RulePin | None = None

    @model_validator(mode="after")
    def exact_origin(self):
        if (self.origin == "ekman") != bool(self.plan_id or self.context_euid):
            raise ValueError(
                "Ekman proposals require a Plan or Plan context. Standalone proposals omit both."
            )
        if self.work_scope != "ordinary" or self.pilot_workset_euid:
            raise ValueError(
                "The lab-approved pool rule requires ordinary material custody"
            )
        return self


class EkmanPoolInvocation(StrictModel):
    euid_spec_versions: dict[str, str]
    project: Literal["dayhoff"]
    key: Literal["daylily.pool-index-uniqueness"]
    release: str = Field(min_length=1)
    release_euid: str = Field(min_length=1)
    invocation_euid: str = Field(min_length=1)
    tenant_id: UUID
    engine_version: str = Field(min_length=1)
    trace_url: str = Field(min_length=1)

    @model_validator(mode="after")
    def declared_versions(self):
        for euid in (self.invocation_euid, self.release_euid):
            if not self.euid_spec_versions.get(euid):
                raise ValueError(
                    "Ekman must declare both invocation and release EUID versions"
                )
        return self


class DecisionResult(StrictModel):
    proposal_euid: str = Field(min_length=1)
    proposal_digest: str = Field(min_length=64, max_length=64)
    rule_pin: RulePin
    outcome: Literal["PASS", "FAIL", "PENDING"]
    findings: list[dict[str, Any]]
    evaluation_id: str = Field(min_length=1)
    evidence: DeweyEvidence
    approval_evidence: DeweyEvidence
    rule_invocation: EkmanPoolInvocation


class ScopeProposal(Action):
    scope: PoolScope
    policy_scope: Literal["lab-approved"] = LAB_POOL_RULE_SCOPE
    rule_pin: RulePin | None = None


class ComposePool(Action, PoolSelection):
    proposal_euid: str = Field(min_length=1)
    decision_receipt_euid: str = Field(min_length=1)
    actual_amounts: dict[str, ContributionAmount] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def actual_sources(self):
        if self.actual_amounts.keys() - set(self.source_well_euids):
            raise ValueError("Observed amounts must name selected source wells")
        return self


class PoolDraw(Action, PoolWorkScope):
    pool_euid: str = Field(min_length=1)
    source_tube_euid: str = Field(min_length=1)
    expected_pool_revision: int = Field(ge=1)
    run_euid: str = Field(min_length=1)
    carrier_euid: str = Field(min_length=1)
    withdrawal_evidence: DeweyEvidence | None = None
    pooling_demand_euids: list[str] = Field(default_factory=list)
    pooling_claim_euids: dict[str, str] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )


class PlanContext(PoolWorkScope):
    plan_id: str = Field(min_length=1)
    activity_key: str = Field(min_length=1)
    stage: Literal["stock", "index", "pool", "draw"]
    platform: Literal["ILMN", "ONT", "ULTIMA"]
    context_kind: Literal["test", "inventory", "batch"] = "test"
    atlas_test_euid: str | None = None
    bench_item_euid: str | None = None
    pooling_demand_euid: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )


class ExpectedAcquisition(StrictModel):
    run_euid: str = Field(min_length=1)
    carrier_euid: str = Field(min_length=1)


class OperatorSelection(StrictModel):
    stock_map_euid: str | None = None
    stock_map_operation_key: str | None = None
    stock_copy_operation_key: str | None = None
    stock_plate: StockPlate | None = None
    stock_assignment_operation_key: str | None = None
    pool: PoolSelection | None = None
    proposal_euid: str | None = None
    pool_commit_operation_key: str | None = None
    draw_operation_key: str | None = None
    draw_operation_keys: list[str] | None = None
    expected_acquisitions: list[ExpectedAcquisition] | None = None
    acquisition_set_closed: bool | None = None
    ont_qc_scope_operation_key: str | None = None
    ont_qc_observed_operation_key: str | None = None


class ContextChoice(Action):
    expected_selection_euid: str | None
    selection: OperatorSelection


class PoolClaim(Action, PoolWorkScope):
    claim_kind: Literal["library", "existing_pool"]


class PoolRelease(Action, PoolWorkScope):
    claim_euid: str = Field(min_length=1)


class SupplementalAction(StrictModel):
    service: Literal["ekman"]
    object_kind: Literal["action"]
    tenant_id: UUID
    euid: str = Field(min_length=1)
    target_euid_spec_version: str = Field(min_length=1)
    revision: Literal["1"]


class PoolingDemand(Action, PoolWorkScope):
    work_key: str = Field(min_length=1)
    origin: Literal["plan", "manual"]
    platform: Literal["ILMN", "ONT", "ULTIMA"]
    library_euid: str = Field(min_length=1)
    purpose: Literal["production", "ont_qc", "ont_production"]
    request_kind: Literal["initial", "top_off", "repool", "resequencing"]
    bench_item_euid: str | None = None
    plan_id: str | None = None
    atlas_test_euid: str | None = None
    reason: str | None = None
    target_pool_euid: str | None = None
    prior_pool_euid: str | None = None
    prior_run_euid: str | None = None
    prior_carrier_euid: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    decision_evidence: DeweyEvidence | None = None
    workflow_action: SupplementalAction | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def identify_work(self):
        if self.workflow_action:
            action = self.workflow_action
            if self.origin != "plan" or self.request_kind == "initial":
                raise ValueError(
                    "Only a supplemental Plan demand may cite a workflow action"
                )
            if self.work_key != f"workflow-action:{action.tenant_id}:{action.euid}":
                raise ValueError(
                    "A supplemental demand must use its assigned workflow action key"
                )
        authority = (self.bench_item_euid, self.plan_id, self.atlas_test_euid)
        if self.origin == "plan" and not all(authority):
            raise ValueError(
                "Plan pooling work needs its completed library item, Plan and Atlas Test"
            )
        if self.origin == "manual" and (
            any(authority) or not (self.reason or "").strip()
        ):
            raise ValueError(
                "Give a reason for manual work; Plan identity comes from a verified Plan"
            )
        if self.purpose != "production" and self.platform != "ONT":
            raise ValueError("ONT QC and ONT production purposes require ONT")
        if (self.request_kind == "top_off") != bool(self.target_pool_euid):
            raise ValueError("Top-off work must name its target pool")
        if (self.request_kind == "repool") != bool(self.prior_pool_euid):
            raise ValueError("Repool work must name the preceding pool")
        if self.request_kind == "resequencing":
            if (
                not self.prior_run_euid
                or self.decision_evidence is None
                or self.decision_evidence.object_kind != "file"
            ):
                raise ValueError(
                    "A resequencing request needs the previous run and its pinned forecast decision file"
                )
        elif self.prior_run_euid or self.prior_carrier_euid or self.decision_evidence:
            raise ValueError(
                "Previous run and forecast decision describe a resequencing request"
            )
        return self
