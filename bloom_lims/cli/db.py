"""Explicit database lifecycle delegation to the published native TapDB CLI."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from cli_core_yo.runtime import get_context

from bloom_lims.cli._registry import EXEMPT_MUTATING, register_group_commands
from bloom_lims.config import (
    apply_runtime_environment,
    get_settings,
    get_tapdb_db_config,
)

if TYPE_CHECKING:
    from cli_core_yo.registry import CommandRegistry
    from cli_core_yo.spec import CliSpec


db_app = typer.Typer(
    help="Native TapDB lifecycle for Bloom's explicit configured target."
)


def _run_tapdb(arguments: list[str]) -> None:
    """Preserve the selected native configuration, attribution and exit status."""
    runtime = apply_runtime_environment(get_settings())
    config_path = Path(runtime.config_path)
    if not config_path.is_absolute() or not config_path.is_file():
        raise RuntimeError(
            "Bloom database commands require an existing absolute TapDB config; "
            "create it with the native tapdb db-config init command first."
        )
    command = [sys.executable, "-m", "daylily_tapdb.cli", "--config", str(config_path)]
    attribution = get_context().invocation.get("attribution")
    if attribution is not None:
        attribution_path = Path(attribution)
        if not attribution_path.is_absolute():
            raise RuntimeError("The attribution envelope path must be absolute")
        command.extend(["--attribution", str(attribution_path)])
    command.extend(arguments)
    environment = os.environ.copy()
    environment.update(
        {
            "AWS_PROFILE": runtime.aws_profile,
            "AWS_REGION": runtime.aws_region,
            "AWS_DEFAULT_REGION": runtime.aws_region,
        }
    )
    result = subprocess.run(command, env=environment)
    if result.returncode:
        raise SystemExit(result.returncode)


def _seed_templates() -> None:
    template_root = Path(__file__).resolve().parents[2] / "config" / "tapdb_templates"
    if not template_root.is_dir():
        raise RuntimeError(
            f"The released Bloom template pack is missing: {template_root}"
        )
    _run_tapdb(
        [
            "db",
            "data",
            "seed",
            "--config",
            str(template_root),
            "--skip-existing",
        ]
    )


@db_app.command("build")
def db_build(
    target: str = typer.Option("local", "--target", help="Local preparation only"),
) -> None:
    """Prepare an explicitly configured local database through native operations.

    Runtime access binding remains a separate native receipt plan/apply operation.
    This command never creates configuration, claims prefixes or resets data.
    """
    if target != "local":
        raise typer.BadParameter(
            "--target must be local; use explicit operator lifecycle commands for Aurora"
        )
    config = get_tapdb_db_config()
    if config["engine_type"] != "local":
        raise typer.BadParameter(
            "The selected TapDB configuration must declare target.engine_type=local"
        )
    for arguments in (
        ["pg", "init"],
        ["pg", "start-local"],
        ["db", "create"],
        ["db", "runtime-principal", "bootstrap", "--apply"],
        ["db", "schema", "apply"],
    ):
        _run_tapdb(arguments)
    _seed_templates()
    typer.echo(
        "Local schema and templates prepared. Plan runtime access with bloom db "
        "bind-runtime --receipt <absolute receipt path>, then apply the reviewed "
        "receipt with the same command and --apply."
    )


@db_app.command("seed")
def db_seed() -> None:
    """Insert released Bloom and native core templates; preserve existing definitions."""
    _seed_templates()


@db_app.command("schema-apply")
def db_schema_apply() -> None:
    """Apply the released native schema to the explicit operator target."""
    _run_tapdb(["db", "schema", "apply"])


@db_app.command("bootstrap-runtime")
def db_bootstrap_runtime(
    apply: bool = typer.Option(
        False, "--apply", help="Apply native runtime-role preparation"
    ),
) -> None:
    """Plan or apply native constrained-role bootstrap without binding schema access."""
    arguments = ["db", "runtime-principal", "bootstrap"]
    if apply:
        arguments.append("--apply")
    _run_tapdb(arguments)


@db_app.command("bind-runtime")
def db_bind_runtime(
    receipt: Path = typer.Option(
        ..., "--receipt", help="Absolute native plan receipt path"
    ),
    apply: bool = typer.Option(
        False, "--apply", help="Apply the reviewed native receipt"
    ),
) -> None:
    """Plan or apply native runtime scope and grants with its exact receipt controls."""
    if not receipt.is_absolute():
        raise typer.BadParameter("--receipt must be an absolute path")
    arguments = ["db", "runtime-principal", "bind", "--receipt", str(receipt)]
    if apply:
        arguments.append("--apply")
    _run_tapdb(arguments)


def register(registry: CommandRegistry, spec: CliSpec) -> None:
    """Register only the maintained native database lifecycle commands."""
    register_group_commands(
        registry,
        "db",
        "Native TapDB lifecycle for the configured target.",
        [
            ("build", db_build, EXEMPT_MUTATING),
            ("seed", db_seed, EXEMPT_MUTATING),
            ("schema-apply", db_schema_apply, EXEMPT_MUTATING),
            ("bootstrap-runtime", db_bootstrap_runtime, EXEMPT_MUTATING),
            ("bind-runtime", db_bind_runtime, EXEMPT_MUTATING),
        ],
    )
