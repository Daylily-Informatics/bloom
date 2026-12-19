"""Bloom embedding surface for TapDB admin sub-application."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

from daylily_tapdb.web import TapdbHostBridge, TapdbHostNavLink, create_tapdb_gui_app
from fastapi import FastAPI

from bloom_lims.config import (
    apply_runtime_environment,
    get_settings,
    get_tapdb_db_config,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TapDBMountConfig:
    enabled: bool
    mount_path: str


def _is_truthy(raw: str | None, *, default: bool) -> bool:
    if raw is None:
        return default
    lowered = str(raw).strip().lower()
    if not lowered:
        return default
    return lowered in {"1", "true", "yes", "on"}


def _normalize_mount_path(raw_path: str | None) -> str:
    mount_path = str(raw_path or "").strip()
    if not mount_path:
        mount_path = "/tapdb"
    if not mount_path.startswith("/"):
        mount_path = f"/{mount_path}"
    if len(mount_path) > 1:
        mount_path = mount_path.rstrip("/")
    if mount_path == "/":
        raise ValueError("BLOOM_TAPDB_MOUNT_PATH must not be root '/'")
    return mount_path


def load_tapdb_mount_config() -> TapDBMountConfig:
    enabled = _is_truthy(os.environ.get("BLOOM_TAPDB_MOUNT_ENABLED"), default=True)
    mount_path = _normalize_mount_path(os.environ.get("BLOOM_TAPDB_MOUNT_PATH"))
    return TapDBMountConfig(enabled=enabled, mount_path=mount_path)


def _request_next_path(request: Any) -> str:
    next_path = str(request.url.path or "/")
    if request.url.query:
        next_path = f"{next_path}?{request.url.query}"
    return next_path


async def _tapdb_host_user(request: Any) -> dict[str, Any] | None:
    from fastapi import HTTPException

    from bloom_lims.api.v1.dependencies import get_api_user
    from bloom_lims.attribution import current_attribution

    try:
        user = await get_api_user(request, credentials=None)
    except HTTPException as exc:
        if exc.status_code == 401:
            return None
        raise
    except (ValueError, LookupError, PermissionError) as exc:
        raise HTTPException(403, str(exc)) from exc
    if user is None:
        return None
    relative_path = request.url.path.removeprefix(load_tapdb_mount_config().mount_path)
    saved_api = any(
        relative_path == path or relative_path.startswith(path + "/")
        for path in (
            "/api/saved-queries",
            "/api/dag-views",
            "/api/saved-query-executors",
        )
    )
    if not saved_api and not user.is_admin:
        raise HTTPException(
            403, "Native administration requires the administrator role"
        )
    saved_read_execution = (
        request.method == "POST"
        and re.fullmatch(r"/api/(?:saved-queries|dag-views)/[^/]+/run", relative_path)
        is not None
    )
    if (
        user.is_token_authenticated
        and user.token_scope == "internal_ro"
        and request.method != "GET"
        and not saved_read_execution
    ):
        raise HTTPException(403, "This delegated credential is read-only")
    attribution = current_attribution()
    return {
        "uid": user.user_id,
        "username": user.email,
        "email": user.email,
        "display_name": user.email,
        "tenant_id": str(user.tenant_id),
        "role": "admin" if user.is_admin else "user",
        "is_active": True,
        "actor_kind": attribution.actor_kind,
        "actor_issuer": attribution.actor_issuer,
        "actor_subject": attribution.actor_subject,
    }


def _build_tapdb_host_bridge() -> TapdbHostBridge:
    auth = get_settings().auth
    return TapdbHostBridge(
        auth_mode="host_session",
        service_name="bloom",
        app_name="Bloom",
        shell_title="Bloom",
        shell_subtitle="TapDB substrate",
        home_url="/",
        login_url=lambda request: (
            f"/login?next={quote(_request_next_path(request), safe='/')}"
        ),
        logout_url="/logout",
        change_password_url=None,
        resolve_user=_tapdb_host_user,
        nav_links=(
            TapdbHostNavLink(label="Dashboard", href="/"),
            TapdbHostNavLink(label="Lab actions", href="/lab-actions"),
            TapdbHostNavLink(label="Graph", href="/dindex2"),
            TapdbHostNavLink(label="API", href="/docs"),
        ),
        extra_stylesheets=("/static/modern/css/bloom_modern.css",),
        template_override_dirs=(
            Path(__file__).resolve().parents[2] / "templates" / "tapdb",
        ),
        extra_context=lambda _request: {
            "bloom_embedded": True,
            "font_static_root": "/static/modern/js",
            "font_preferences_path": "/api/v1/me/preferences",
            "account_preferences_url": urljoin(
                auth.external_broker.login_url, "/account/preferences"
            )
            if auth.mode == "external_broker"
            else "",
        },
    )


def _load_tapdb_admin_app(
    *,
    config_path: str,
    client_id: str,
    database_name: str,
):
    if not str(config_path or "").strip():
        raise RuntimeError("TapDB admin mount requires an explicit tapdb_config_path.")
    candidate_config_path = Path(config_path).expanduser()
    if not candidate_config_path.is_absolute():
        raise RuntimeError("TapDB admin mount requires an absolute tapdb_config_path.")
    resolved_config_path = candidate_config_path.resolve()
    from bloom_lims.domain.labware_projection import labware_query_executors

    cfg = get_tapdb_db_config()
    from bloom_lims.domain.labware_presentation import presentation_router

    executors = labware_query_executors(
        domain_code=cfg["domain_code"], owner_repo_name=cfg["owner_repo_name"]
    )
    native_app = create_tapdb_gui_app(
        config_path=str(resolved_config_path),
        host_bridge=_build_tapdb_host_bridge(),
        saved_query_executors=executors,
    )
    native_app.app.include_router(
        presentation_router(config_path=str(resolved_config_path), executors=executors)
    )
    return native_app


def mount_tapdb_admin_subapp(app: FastAPI) -> TapDBMountConfig | None:
    config = load_tapdb_mount_config()
    if not config.enabled:
        logger.info("TapDB mount disabled by BLOOM_TAPDB_MOUNT_ENABLED=0")
        return None

    runtime_ctx = apply_runtime_environment()
    try:
        tapdb_admin_app = _load_tapdb_admin_app(
            config_path=runtime_ctx.config_path,
            client_id=runtime_ctx.client_id,
            database_name=runtime_ctx.database_name,
        )
    except Exception as exc:
        raise RuntimeError(
            "Bloom startup aborted: TapDB mount is enabled but TapDB admin app failed to load"
        ) from exc

    app.mount(config.mount_path, tapdb_admin_app, name="tapdb_gui")
    logger.info("Mounted TapDB GUI app at %s", config.mount_path)
    return config
