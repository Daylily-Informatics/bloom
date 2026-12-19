"""Container foreground entrypoint for Bloom."""

from __future__ import annotations

import os
from pathlib import Path


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def _required_absolute_file(name: str) -> Path:
    path = Path(_required_env(name))
    if not path.is_absolute():
        raise RuntimeError(f"{name} must be an absolute path")
    if not path.is_file():
        raise RuntimeError(f"{name} does not exist: {path}")
    return path


def _start_server(**kwargs: object) -> None:
    from bloom_lims.cli.server import launch_server

    launch_server(container=True, **kwargs)


def _initialize_runtime_context(config_path: Path) -> None:
    """Select explicit service settings without constructing a fake CLI invocation."""
    from cli_core_yo.runtime import service_settings

    from bloom_lims.cli import spec

    service_settings(spec, config=config_path)


def _initialize_tapdb_context() -> None:
    from daylily_tapdb.cli.context import set_cli_context

    from bloom_lims.config import apply_runtime_environment, get_settings

    runtime_ctx = apply_runtime_environment(get_settings())
    tapdb_config_path = Path(runtime_ctx.config_path).resolve()
    if not tapdb_config_path.is_absolute() or not tapdb_config_path.is_file():
        raise RuntimeError(
            "Bloom requires an existing absolute TapDB runtime config: "
            f"{tapdb_config_path}"
        )
    set_cli_context(
        client_id=runtime_ctx.client_id,
        database_name=runtime_ctx.database_name,
        config_path=tapdb_config_path,
    )


def _verify_existing_tapdb() -> None:
    """Fail startup unless the released schema and required templates exist."""
    from uuid import UUID, uuid4

    from daylily_tapdb import require_seeded_templates
    from daylily_tapdb.external_references import (
        OPAQUE_IDENTIFIER_TEMPLATE_CODE,
        TAPDB_OBJECT_TEMPLATE_CODE,
    )
    from daylily_tapdb.issuance import profile_from_config
    from daylily_tapdb.security_context import Attribution
    from daylily_tapdb.templates.loader import load_template_configs

    from bloom_lims.config import get_tapdb_db_config
    from bloom_lims.domain.labware import VERSIONED_XRF_TEMPLATE
    from bloom_lims.native_runtime import database_session

    cfg = get_tapdb_db_config()
    profile = profile_from_config(cfg)

    template_root = Path(__file__).resolve().parents[1] / "config" / "tapdb_templates"
    definitions = load_template_configs(template_root)
    requirements = {
        (
            "/".join(
                str(item[key]).strip()
                for key in ("category", "type", "subtype", "version")
            )
            + "/",
            str(item["instance_prefix"]).strip().upper(),
        )
        for item in definitions
    }
    requirements.update(
        {
            (OPAQUE_IDENTIFIER_TEMPLATE_CODE, profile.instance_prefix("XRF")),
            (TAPDB_OBJECT_TEMPLATE_CODE, profile.instance_prefix("XRF")),
            (VERSIONED_XRF_TEMPLATE, profile.instance_prefix("XRF")),
        }
    )
    if not requirements:
        raise RuntimeError("Bloom has no released TapDB template requirements")
    operation_id = str(uuid4())
    actor = Attribution(
        "service", "bloom", "bloom-startup", "bloom", operation_id, operation_id
    )
    with database_session(actor=actor, tenant_id=UUID(cfg["tenant_id"])) as session:
        require_seeded_templates(
            session,
            sorted(requirements),
            domain_code=cfg["domain_code"],
            app_name="Bloom",
        )


def main() -> None:
    config_path = _required_absolute_file("BLOOM_CONFIG_PATH")
    _initialize_runtime_context(config_path)
    _initialize_tapdb_context()
    _verify_existing_tapdb()
    _start_server(
        port=int(_required_env("PORT")),
        host=_required_env("HOST"),
        reload=False,
        background=False,
        ssl=False,
        cert=None,
        key=None,
    )


if __name__ == "__main__":
    main()
