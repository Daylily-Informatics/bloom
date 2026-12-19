"""Authorized EUID label requests through Bloom's selected print provider."""

from __future__ import annotations

from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from bloom_lims.api.v1.dependencies import APIUser, require_read, require_write
from bloom_lims.api.v1.labware import service_for
from bloom_lims.integrations.printing import get_print_provider
from bloom_lims.integrations.zebra_day.client import ZebraDayIntegrationError

router = APIRouter(prefix="/printing", tags=["Printing"])


class LabelFields(BaseModel):
    """Explicit label text retained in the accepted print request."""

    model_config = ConfigDict(extra="forbid")
    alt_a: str = ""
    alt_b: str = ""
    alt_c: str = ""
    alt_d: str = ""
    alt_e: str = ""
    alt_f: str = ""


class PrintJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    euid: str = Field(
        min_length=1, description="Persisted Bloom object used as the label barcode"
    )
    lab: str | None = Field(
        default=None, min_length=1, description="Optional intended printer-service lab"
    )
    printer_euid: str | None = Field(
        default=None,
        min_length=1,
        description="Optional actual printer identity from its owning service",
    )
    label_zpl_style: str | None = Field(
        default=None, min_length=1, description="Optional intended label profile"
    )
    copies: int = Field(default=1, ge=1, le=20)
    request_id: UUID | None = None
    label_fields: LabelFields = Field(
        default_factory=LabelFields,
        description="Label JSON; values are printed as supplied",
    )


@router.get("/status")
def status(user: APIUser = Depends(require_read)):
    return get_print_provider().status()


@router.get("/labs")
def labs(user: APIUser = Depends(require_read)):
    return {"labs": get_print_provider().list_labs()}


@router.get("/printers")
def printers(lab: str = Query(min_length=1), user: APIUser = Depends(require_read)):
    return {"lab": lab, "printers": get_print_provider().list_printers(lab=lab)}


@router.get("/label-profiles")
def label_profiles(user: APIUser = Depends(require_read)):
    return {"label_profiles": get_print_provider().list_label_profiles()}


@router.post("/jobs")
def submit_job(payload: PrintJobRequest, user: APIUser = Depends(require_write)):
    with service_for(user) as service:
        service.object(payload.euid)
    provider = get_print_provider()
    try:
        result = provider.submit_print_job(**payload.model_dump(mode="json"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ZebraDayIntegrationError as exc:
        raise HTTPException(
            503, "Print destination configuration is unavailable"
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            502, "Print dispatch response unavailable. Check the original request."
        ) from exc
    result.pop("zpl_content", None)
    return result


@router.get("/jobs/{request_id}")
def get_job(
    request_id: UUID,
    euid: str = Query(min_length=1),
    user: APIUser = Depends(require_write),
):
    with service_for(user) as service:
        service.object(euid)
    try:
        result = get_print_provider().get_print_job(str(request_id))
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            404 if exc.response.status_code == 404 else 502, "Print request unavailable"
        ) from exc
    except (ZebraDayIntegrationError, httpx.HTTPError) as exc:
        raise HTTPException(503, "Print request unavailable") from exc
    if result is None or result.get("barcode_euid") != euid:
        raise HTTPException(404, "Print request unavailable")
    result.pop("zpl_content", None)
    return result
