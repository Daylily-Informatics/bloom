"""Explicit observed-run API; all writes use native labware operation receipts."""

from __future__ import annotations

import os
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, model_validator

from bloom_lims.api.v1.dependencies import APIUser, require_write
from bloom_lims.api.v1.labware import action, service_for
from bloom_lims.domain.observed_runs import ObservedRunService
from bloom_lims.domain.sequence_transfers import SequenceTransferService
from bloom_lims.schemas.labware import Action, ReferenceTarget, StrictModel

router = APIRouter(prefix="/lab-actions/labware", tags=["Observed sequencing runs"])


class ObservedObject(StrictModel):
    euid: str | None = Field(default=None, min_length=1)
    identifier: str | None = Field(default=None, min_length=1, max_length=240)
    source_system: str | None = Field(default=None, min_length=1, max_length=120)
    name: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def exact_observation(self):
        if self.euid is not None:
            if any(
                value is not None
                for value in (self.identifier, self.source_system, self.name)
            ):
                raise ValueError(
                    "Supply an existing EUID or an actual named source identifier, not both"
                )
        elif any(
            value is None for value in (self.identifier, self.source_system, self.name)
        ):
            raise ValueError(
                "A new observed object requires identifier, source_system and name"
            )
        return self


class OwyState(StrictModel):
    issuer: Literal["owy"]
    uri: str = Field(min_length=1)
    dataset_revision: str = Field(min_length=1)


class ObservedRunRequest(Action):
    physical_run_key: str | None = Field(
        default=None, min_length=1, max_length=320, exclude_if=lambda v: v is None
    )
    name: str = Field(min_length=1)
    platform: Literal["ILMN", "ONT", "ULTIMA"]
    source_system: str = Field(min_length=1)
    run_type: str = Field(min_length=1)
    storage_uri: str = Field(min_length=1)
    dataset_revision: str = Field(min_length=1)
    source_fingerprint: dict[str, Any]
    owy_state: OwyState | None = None
    instrument: ObservedObject | None
    flowcells: list[ObservedObject]
    pool_material_euid: str | None
    references: list[ReferenceTarget] = Field(default_factory=list)


class TestingInstrumentRequest(Action):
    platform: Literal["ILMN", "ONT", "ULTIMA"]
    identifier: str = Field(min_length=1)
    source_system: str = Field(min_length=1)
    labcode: str = Field(min_length=1)


@router.post("/testing-instruments")
def declare_testing_instrument(
    payload: TestingInstrumentRequest, user: APIUser = Depends(require_write)
):
    return action(
        "declare_testing_instrument", payload, user, service_class=ObservedRunService
    )


def owy_registrar(user: APIUser = Depends(require_write)):
    if not (
        user.is_token_authenticated
        and user.is_service_account
        and user.user_id
        and user.user_id == os.environ.get("BLOOM_OWY_REGISTRAR_EUID")
    ):
        raise HTTPException(403, "This operation requires the assigned OWY registrar")
    return user


@router.post("/observed-runs")
def register_observed_run(
    payload: ObservedRunRequest, user: APIUser = Depends(require_write)
):
    data = payload.model_dump(mode="json")
    if payload.owy_state or payload.source_system == "offwithyou-seqnas-xfer":
        owy_registrar(user)
        if payload.physical_run_key is None:
            raise HTTPException(400, "OWY must supply the physical run key")
    if payload.owy_state is None:
        data.pop("owy_state")
    else:
        if payload.owy_state.dataset_revision != payload.dataset_revision:
            raise HTTPException(
                400, "The OWY state must identify this exact observed dataset revision"
            )
        uri = urlparse(payload.owy_state.uri)
        if (
            uri.scheme != "s3"
            or not uri.netloc
            or not uri.path.strip("/")
            or uri.path.endswith("/")
            or uri.query
            or uri.fragment
        ):
            raise HTTPException(400, "Supply the OWY state object as a complete S3 URI")
    key, operation, workset = (
        data.pop("operation_key"),
        data.pop("operation"),
        data.pop("workset_euid"),
    )
    with service_for(user, operation_key=key) as native:
        service = ObservedRunService(
            native.session,
            tenant_id=native.tenant_id,
            email=native.email,
            domain_code=native.domain_code,
            owner_repo_name=native.owner_repo_name,
        )
        return service.execute(
            "register_observed_run",
            data,
            operation_key=key,
            operation=operation,
            workset_euid=workset,
        )


class PrefixRevision(StrictModel):
    prefix_euid: str = Field(min_length=1)
    prefix_euid_spec_version: str = Field(min_length=1)
    target_euid: str = Field(min_length=1)
    target_euid_spec_version: str = Field(min_length=1)
    target_tenant_id: UUID | None

    @model_validator(mode="after")
    def separate_identities(self):
        if self.prefix_euid == self.target_euid:
            raise ValueError("Dewey assigns separate prefix and revision identities")
        return self


class SequenceOutput(Action):
    run_euid: str = Field(min_length=1)
    source_revision: PrefixRevision
    evidence: dict[str, Any]


class TransferBegin(Action):
    run_euid: str = Field(min_length=1)
    attempt_key: str = Field(min_length=1, max_length=240)
    target_uri: str = Field(min_length=1)
    source_revision: PrefixRevision | None = None
    evidence: dict[str, Any]


class TransferReport(Action):
    transfer_euid: str = Field(min_length=1)
    attempt_key: str = Field(min_length=1, max_length=240)
    sequence: int = Field(ge=1, strict=True)
    state: Literal["copying", "copy_succeeded", "registered", "failed"]
    source_revision: PrefixRevision | None = None
    transferred_revision: PrefixRevision | None = None
    evidence: dict[str, Any]

    @model_validator(mode="after")
    def complete_registration(self):
        if self.state == "copy_succeeded" and self.source_revision is None:
            raise ValueError(
                "A completed copy requires the exact Dewey source revision"
            )
        if (self.state == "registered") != (self.transferred_revision is not None):
            raise ValueError(
                "Only a registered copy must supply the transferred revision"
            )
        return self


@router.post("/sequence-outputs")
def register_output(payload: SequenceOutput, user: APIUser = Depends(owy_registrar)):
    return action(
        "register_output", payload, user, service_class=SequenceTransferService
    )


@router.post("/sequence-transfers/begin")
def begin_transfer(payload: TransferBegin, user: APIUser = Depends(owy_registrar)):
    return action(
        "begin_transfer", payload, user, service_class=SequenceTransferService
    )


@router.post("/sequence-transfers/report")
def report_transfer(payload: TransferReport, user: APIUser = Depends(owy_registrar)):
    return action(
        "report_transfer", payload, user, service_class=SequenceTransferService
    )
