"""Authenticated page shells; all object reads and actions use published APIs."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from bloom_lims.gui.deps import require_auth
from bloom_lims.gui.jinja import templates

router = APIRouter()


def page(request: Request, user: dict, template: str, **context) -> HTMLResponse:
    if not request.app.openapi_url:
        raise RuntimeError("Bloom's published OpenAPI document is required by the GUI")
    return HTMLResponse(
        templates.get_template(template).render(
            request=request,
            udat=user,
            user=user,
            page_config={
                "openapi_path": request.app.openapi_url,
                "labware_api_base": "/api/v1/labware",
                "lab_actions_api_base": "/api/v1/lab-actions/labware",
                "printing_api_base": "/api/v1/printing",
                "can_write": "bloom:write" in user["permissions"],
                "can_admin": "bloom:admin" in user["permissions"],
            },
            **context,
        )
    )


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, user=Depends(require_auth)):
    return page(request, user, "modern/dashboard.html")


@router.get("/lab-actions", response_class=HTMLResponse)
def lab_actions(request: Request, user=Depends(require_auth)):
    return page(request, user, "modern/lab_actions.html")


@router.get("/bench", response_class=HTMLResponse)
def bench(request: Request, user=Depends(require_auth)):
    return page(request, user, "modern/bench.html")


@router.get("/objects/{euid}", response_class=HTMLResponse)
def object_page(euid: str, request: Request, user=Depends(require_auth)):
    return page(request, user, "modern/labware_object.html", object_euid=euid)


@router.get("/help", response_class=HTMLResponse)
def help_page(request: Request, user=Depends(require_auth)):
    return page(request, user, "modern/labware_help.html")
