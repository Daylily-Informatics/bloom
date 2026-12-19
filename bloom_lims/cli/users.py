"""Tenant administrator appointments and separately authorized native operations."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

import httpx
import typer
from daylily_auth_cognito.errors import InvalidCredentials, Unavailable

from bloom_lims.auth.appointments import consume_approval, current_native_admin
from bloom_lims.auth.native import native_authorization
from bloom_lims.cli._registry import EXEMPT, EXEMPT_MUTATING, register_group_commands
from bloom_lims.config import get_settings
from bloom_lims.gui.web_session import public_origin
from bloom_lims.native_runtime import database_session

if TYPE_CHECKING:
    from cli_core_yo.registry import CommandRegistry
    from cli_core_yo.spec import CliSpec


def _proof(path: Path):
    if not path.is_absolute():
        raise typer.BadParameter(
            "Use the absolute path of the private Login approval response"
        )
    try:
        with os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "r", encoding="utf-8"
        ) as source:
            if os.fstat(source.fileno()).st_mode & 0o077:
                raise typer.BadParameter(
                    "The Login approval file must be private to its owner"
                )
            approval = json.load(source)["approval"]
        if not isinstance(approval, str) or not approval:
            raise ValueError
        return approval
    except (OSError, ValueError, KeyError, TypeError):
        raise typer.BadParameter(
            "Supply the private JSON response containing a fresh Login approval"
        ) from None


def _appointment(action, tenant_id, operation_id, approval_file):
    auth = get_settings().auth
    if auth.mode != "external_broker" or auth.external_broker.service_id != "bloom":
        raise typer.BadParameter(
            "Configure the registered Bloom service before using Login approvals"
        )
    url = public_origin() + "/api/v1/admin/appointments/" + action
    try:
        response = httpx.post(
            url,
            json={"tenant_id": str(tenant_id), "operation_id": str(operation_id)},
            headers={"X-DAYLILY-Delegation": _proof(approval_file)},
            verify=auth.external_broker.ca_bundle or True,
            follow_redirects=False,
        )
        if not response.is_success:
            raise typer.BadParameter(
                f"Bloom returned HTTP {response.status_code}. For expired or consumed approvals, "
                "ask Login for fresh proof with the same operation ID and unchanged request."
            )
        result = response.json()
    except (httpx.HTTPError, ValueError):
        raise typer.BadParameter(
            "Appointment outcome unavailable. Obtain fresh proof and replay the same operation ID."
        ) from None
    typer.echo(json.dumps(result, sort_keys=True))


def designate_first_owner(
    tenant_id: UUID = typer.Option(..., "--tenant-id"),
    operation_id: UUID = typer.Option(..., "--operation-id"),
    approval_file: Path = typer.Option(..., "--approval-file"),
):
    """Record Login's named first-owner designation. This grants no native membership."""
    _appointment("designate_first_owner", tenant_id, operation_id, approval_file)


def accept_first_owner(
    tenant_id: UUID = typer.Option(..., "--tenant-id"),
    operation_id: UUID = typer.Option(..., "--operation-id"),
    approval_file: Path = typer.Option(..., "--approval-file"),
):
    """Accept a recorded designation as that named administrator. Use a distinct acceptance approval."""
    _appointment("accept_first_owner", tenant_id, operation_id, approval_file)


def appoint_admin(
    tenant_id: UUID = typer.Option(..., "--tenant-id"),
    operation_id: UUID = typer.Option(..., "--operation-id"),
    approval_file: Path = typer.Option(..., "--approval-file"),
):
    """Apply a Login administrator appointment where a current native administrator already exists."""
    _appointment("appoint_admin", tenant_id, operation_id, approval_file)


def _admin(tenant, operation_id, approval_file, action, intent):
    try:
        actor, receipt = consume_approval(
            _proof(approval_file),
            tenant_id=tenant,
            operation_id=operation_id,
            purpose=action,
            request_id=str(operation_id),
        )
        if receipt.get("request") != intent:
            raise PermissionError(
                "The approved native administrator request differs from the command"
            )
        return actor, receipt
    except (InvalidCredentials, Unavailable, PermissionError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from None


def kahlo_graph_reader(
    admin_token_file: Path = typer.Option(..., "--admin-token-file"),
):
    """Look up the Kahlo reader in the existing administrator credential's native tenant."""
    if not admin_token_file.is_absolute():
        raise typer.BadParameter(
            "Use the absolute private administrator credential path"
        )
    try:
        with os.fdopen(
            os.open(admin_token_file, os.O_RDONLY | os.O_NOFOLLOW),
            "r",
            encoding="ascii",
        ) as src:
            if os.fstat(src.fileno()).st_mode & 0o077:
                raise typer.BadParameter(
                    "The administrator credential file must be private"
                )
            token = src.read().removesuffix("\n")
        if not token or not token.isprintable() or any(c.isspace() for c in token):
            raise ValueError
        response = httpx.get(
            public_origin() + "/api/v1/admin/graph-readers/kahlo",
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            verify=get_settings().auth.external_broker.ca_bundle or True,
        )
        if not response.is_success:
            raise typer.BadParameter(
                f"Bloom returned HTTP {response.status_code} for Kahlo membership"
            )
        result = response.json()
    except (OSError, httpx.HTTPError, ValueError):
        raise typer.BadParameter(
            "The administrator credential or graph-reader endpoint is unavailable"
        ) from None
    typer.echo(json.dumps(result, sort_keys=True))


def provision_identity(
    tenant_id: UUID = typer.Option(..., "--tenant-id"),
    issuer: str = typer.Option(
        ..., "--issuer", help="Exact verified identity-provider issuer"
    ),
    subject: str = typer.Option(..., "--subject", help="Exact provider subject"),
    email: str = typer.Option(..., "--email"),
    name: str = typer.Option(..., "--name"),
    group: list[str] = typer.Option(
        ..., "--group", help="Repeat explicit canonical Bloom groups"
    ),
    approval_file: Path = typer.Option(..., "--approval-file"),
    operation_id: UUID = typer.Option(..., "--operation-id"),
):
    """Provision a member as an existing native administrator. First setup requires explicit acceptance."""
    intent = {
        "issuer": issuer,
        "subject": subject,
        "email": email,
        "name": name,
        "groups": group,
    }
    actor, receipt = _admin(
        tenant_id, operation_id, approval_file, "provision_identity", intent
    )
    with database_session(actor=actor, tenant_id=tenant_id) as session:
        service = native_authorization(session, tenant_id=tenant_id)
        current_native_admin(service, actor, receipt["actor"]["email"])
        result = service.provision_receipt(
            issuer=issuer, subject=subject, email=email, name=name, groups=group
        )
        session.commit()
    typer.echo(json.dumps(result, sort_keys=True))


def issue_token(
    tenant_id: UUID = typer.Option(..., "--tenant-id"),
    owner_euid: str = typer.Option(..., "--owner-euid"),
    approval_file: Path = typer.Option(..., "--approval-file"),
    operation_id: UUID = typer.Option(..., "--operation-id"),
    token_name: str = typer.Option(..., "--token-name"),
    scope: str = typer.Option(..., "--scope"),
    expires_in_days: int = typer.Option(..., "--expires-in-days"),
    credential_output: Path = typer.Option(
        ..., "--credential-output", help="New absolute private file"
    ),
    note: str | None = typer.Option(None, "--note"),
):
    """Issue a separate scoped credential. Write its value only to a new private destination."""
    if not credential_output.is_absolute():
        raise typer.BadParameter("Use an absolute credential output path")
    intent = {
        "owner_euid": owner_euid,
        "token_name": token_name,
        "scope": scope,
        "expires_in_days": expires_in_days,
    }
    actor, receipt = _admin(
        tenant_id, operation_id, approval_file, "issue_token", intent
    )
    try:
        fd = os.open(
            credential_output,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
    except OSError:
        raise typer.BadParameter(
            "The credential requires a new private output file"
        ) from None
    with os.fdopen(fd, "w", encoding="ascii") as destination:
        with database_session(actor=actor, tenant_id=tenant_id) as session:
            service = native_authorization(session, tenant_id=tenant_id)
            principal = current_native_admin(service, actor, receipt["actor"]["email"])
            result = service.issue_token(
                owner_euid=owner_euid,
                actor=principal,
                name=token_name,
                scope=scope,
                expires_in_days=expires_in_days,
                note=note,
            )
            destination.write(result.pop("plaintext_token") + "\n")
            destination.flush()
            session.commit()
    token = result["token"]
    metadata = {
        key: token[key]
        for key in (
            "token_id",
            "user_id",
            "tenant_id",
            "scope",
            "status",
            "expires_at",
            "created_at",
        )
    }
    if "audience" in token:
        metadata["audience"] = token["audience"]
    typer.echo(json.dumps(metadata, sort_keys=True))


def register(registry: CommandRegistry, spec: CliSpec):
    register_group_commands(
        registry,
        "users",
        "Native Bloom tenant identity operations.",
        [
            ("designate-first-owner", designate_first_owner, EXEMPT_MUTATING),
            ("accept-first-owner", accept_first_owner, EXEMPT_MUTATING),
            ("appoint-admin", appoint_admin, EXEMPT_MUTATING),
            ("provision-identity", provision_identity, EXEMPT_MUTATING),
            ("kahlo-graph-reader", kahlo_graph_reader, EXEMPT),
            ("issue-token", issue_token, EXEMPT_MUTATING),
        ],
    )
