"""Labware viewer page. Projection and saved changes belong to public APIs."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse

from bloom_lims.gui.deps import require_auth
from bloom_lims.gui.jinja import templates
from bloom_lims.gui.web_session import public_origin

router = APIRouter()


@router.get("/dindex2", response_class=HTMLResponse)
def dindex2(
    request: Request,
    start_euid: str | None = None,
    depth: int = Query(12, ge=0, le=12),
    max_nodes: int = Query(2000, ge=1, le=2000),
    user=Depends(require_auth),
):
    return HTMLResponse(
        templates.get_template("modern/dag_explorer.html").render(
            request=request,
            udat=user,
            user=user,
            start_euid=start_euid,
            depth=depth,
            max_nodes=max_nodes,
            labware_api_path="/api/v1/labware/graph",
            native_saved_api_base="/tapdb/api",
            owner_origin=public_origin(),
        )
    )
