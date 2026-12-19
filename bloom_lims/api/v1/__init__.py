"""Published Bloom vlfg-7 APIs; native template and view APIs live at /tapdb/api."""

from fastapi import APIRouter

from bloom_lims import __version__

from .admin_auth import router as admin_auth_router
from .appointments import router as appointments_router
from .atlas_staff import router as atlas_staff_router
from .auth import preferences_router
from .auth import router as auth_router
from .bench import router as bench_router
from .index_stock import router as index_stock_router
from .labware import router as labware_router
from .observed_runs import router as observed_runs_router
from .printing import router as printing_router
from .user_api_tokens import router as user_api_tokens_router

router = APIRouter(prefix="/api/v1", tags=["API v1"])
for child in (
    auth_router,
    preferences_router,
    admin_auth_router,
    appointments_router,
    user_api_tokens_router,
    labware_router,
    atlas_staff_router,
    bench_router,
    index_stock_router,
    observed_runs_router,
    printing_router,
):
    router.include_router(child)


@router.get("/")
async def api_v1_info():
    return {
        "version": __version__,
        "deployment_contract": "vlfg-7",
        "documentation": "/docs",
        "endpoints": {
            "labware": "/api/v1/labware",
            "lab_actions": "/api/v1/lab-actions/labware",
            "auth": "/api/v1/auth",
            "user_tokens": "/api/v1/user-tokens",
            "admin_appointments": "/api/v1/admin/appointments/{action}",
            "admin_auth": "/api/v1/admin/groups",
            "printing": "/api/v1/printing",
            "native_templates": "/tapdb/api/templates",
            "saved_queries": "/tapdb/api/saved-queries",
            "dag_views": "/tapdb/api/dag-views",
        },
    }
