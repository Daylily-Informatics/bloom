"""Bloom tenant administrator appointments, independent of sign-in and issuance."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from uuid import UUID

import httpx
from daylily_auth_cognito.errors import InvalidCredentials, Unavailable
from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records
from daylily_tapdb.security_context import Attribution
from sqlalchemy import select

from bloom_lims.auth.native import (
    GROUP_TEMPLATE,
    MEMBERSHIP,
    PRINCIPAL_TEMPLATE,
    identity_key,
    native_authorization,
    props,
)
from bloom_lims.auth.rbac import BLOOM_ADMIN_GROUP, Role
from bloom_lims.auth.workforce import require_access_admin_email
from bloom_lims.config import get_settings
from bloom_lims.native_runtime import database_session


def consume_approval(credential, *, tenant_id, operation_id, purpose, request_id):
    """Login consumes one exact signed human decision over its registered channel."""
    settings = get_settings().auth
    broker = settings.external_broker
    if (
        settings.mode != "external_broker"
        or broker.service_id != "bloom"
        or not broker.service_token
        or not broker.login_url
        or not broker.handoff_exchange_url
    ):
        raise Unavailable("Configure Bloom's registered Login service")
    if not credential or not tenant_id.int or not operation_id.int:
        raise ValueError(
            "Supply a nonzero tenant, operation ID and one-use Login approval"
        )
    try:
        response = httpx.post(
            broker.handoff_exchange_url,
            headers={
                "Authorization": f"Bearer {broker.service_token}",
                "X-DAYLILY-Service-ID": "bloom",
            },
            json={
                "delegation": {
                    "action": "consume_bloom_approval",
                    "credential": credential,
                    "purpose": purpose,
                    "operation_id": str(operation_id),
                    "tenant_id": str(tenant_id),
                }
            },
            verify=broker.ca_bundle or True,
            follow_redirects=False,
            timeout=10.0,
        )
        if response.status_code == 401:
            raise InvalidCredentials(
                "Obtain a fresh one-use Login approval for the same operation"
            )
        if response.status_code == 403:
            raise PermissionError("Login denied this human or operation")
        response.raise_for_status()
        receipt = response.json()
        if (
            receipt["destination_service"] != "bloom"
            or receipt["tenant_id"] != str(tenant_id)
            or receipt["action"] != purpose
            or receipt["operation_id"] != str(operation_id)
            or not receipt["actor"]["subject"]
        ):
            raise PermissionError("Login approval does not match this Bloom operation")
        require_access_admin_email(receipt["actor"]["email"])
        if purpose in {"designate_first_owner", "accept_first_owner", "appoint_admin"}:
            require_access_admin_email(receipt["recipient"]["email"])
            if (
                not receipt["recipient"]["subject"]
                or not receipt["event_id"]
                or receipt["recipient_email"] != receipt["recipient"]["email"]
            ):
                raise PermissionError("Missing verified recipient")
            if purpose == "accept_first_owner":
                if (
                    receipt["actor"] != receipt["recipient"]
                    or not receipt["designation_id"]
                ):
                    raise PermissionError(
                        "The designated administrator must explicitly accept"
                    )
            elif not receipt["source_service"] or receipt["source_role"] not in {
                "admin",
                "directory_admin",
                "global_admin",
            }:
                raise PermissionError("Missing appointment authority")
    except (PermissionError, InvalidCredentials):
        raise
    except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError) as exc:
        raise Unavailable("Login's registered approval service is unavailable") from exc
    actor = Attribution(
        "human",
        broker.login_url,
        receipt["actor"]["subject"],
        "bloom",
        request_id,
        str(operation_id),
    )
    return actor, receipt


def _history(service, admin):
    """Never filter out a removed membership or an inactive/deleted principal."""
    tenant = service.tenant_id
    members = (
        select(generic_instance_lineage.uid)
        .where(
            generic_instance_lineage.tenant_id == tenant,
            generic_instance_lineage.domain_code == service.domain_code,
            generic_instance_lineage.issuer_app_code == service.owner_repo_name,
            generic_instance_lineage.parent_instance_uid == admin.uid,
            generic_instance_lineage.relationship_type == MEMBERSHIP,
        )
        .limit(1)
    )
    if service.session.scalar(members) is not None:
        return True
    category, kind, subtype, version = PRINCIPAL_TEMPLATE.split("/")
    return (
        service.session.scalar(
            select(generic_instance.uid)
            .where(
                generic_instance.tenant_id == tenant,
                generic_instance.domain_code == service.domain_code,
                generic_instance.issuer_app_code == service.owner_repo_name,
                generic_instance.category == category,
                generic_instance.type == kind,
                generic_instance.subtype == subtype,
                generic_instance.version == version,
            )
            .limit(1)
        )
        is not None
    )


def _grant_admin(service, issuer, recipient):
    principal = service.session.scalar(
        service._query(PRINCIPAL_TEMPLATE).where(
            generic_instance.identity_key == identity_key(issuer, recipient["subject"])
        )
    )
    if principal is None:
        resolved, [membership] = service.grant_identity(
            issuer=issuer,
            subject=recipient["subject"],
            email=recipient["email"],
            name=recipient["email"],
            groups=[BLOOM_ADMIN_GROUP],
        )
    else:
        data = props(principal)
        if (
            data.get("email") != recipient["email"]
            or data.get("identity_subject") != recipient["subject"]
            or data.get("identity_issuer") != issuer
            or data.get("is_active") is not True
        ):
            raise PermissionError(
                "The native identity is inactive or belongs to another account"
            )
        membership = service.add_membership(principal.euid, BLOOM_ADMIN_GROUP)
        resolved = service.resolve_principal(principal.euid)
    return {
        "principal_euid": resolved.principal_euid,
        "membership_euid": membership["membership_euid"],
        "membership_revision": membership["record_revision"],
    }


def _has_active_owner(service, group):
    query = (
        select(generic_instance.uid)
        .join(
            generic_instance_lineage,
            generic_instance.uid == generic_instance_lineage.child_instance_uid,
        )
        .where(
            *service._scope(generic_instance),
            *service._scope(generic_instance_lineage),
            generic_instance_lineage.parent_instance_uid == group.uid,
            generic_instance_lineage.relationship_type == MEMBERSHIP,
            generic_instance.bstatus.not_in(("inactive", "disabled", "deleted")),
            generic_instance.json_addl["properties"]["is_active"]
            .as_boolean()
            .is_(True),
        )
    )
    return service.session.scalar(query.limit(1)) is not None


def _apply(service, actor, receipt):
    # This tenant's native administrator group is the one serialization point.
    # Its guarded revisions retain the original designation and acceptance after revocation.
    group = service._claim(
        GROUP_TEMPLATE,
        "bloom.group/v2:" + BLOOM_ADMIN_GROUP,
        BLOOM_ADMIN_GROUP,
        {"group_code": BLOOM_ADMIN_GROUP, "is_active": True},
    ).instance
    lock_records(service.session, [group])
    if group.is_deleted or props(group).get("is_active") is not True:
        raise PermissionError("The tenant's administrator group is closed")
    payload = deepcopy(group.json_addl)
    records = payload["properties"].setdefault("admin_appointments", {})
    key = receipt["operation_id"]
    previous = records.get(key)
    if previous is not None:
        if previous["login"] != receipt or previous["issuer"] != actor.actor_issuer:
            raise RevisionConflict(
                "Operation ID already belongs to a different appointment"
            )
        return {**previous, "replayed": True}

    action = receipt["action"]
    owner = payload["properties"].get("first_owner")
    result = {
        "login": receipt,
        "issuer": actor.actor_issuer,
        "group_euid": group.euid,
        "group_code": BLOOM_ADMIN_GROUP,
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    if action == "appoint_admin":
        if not _has_active_owner(service, group):
            raise RevisionConflict(
                "A tenant without current owners needs first setup or separate recovery"
            )
        result.update(_grant_admin(service, actor.actor_issuer, receipt["recipient"]))
    elif action == "designate_first_owner":
        if owner or _history(service, group):
            raise RevisionConflict(
                "This tenant has already established or designated its first owner"
            )
        payload["properties"]["first_owner"] = {"designation_id": key}
    elif action == "accept_first_owner":
        if not owner or owner["designation_id"] != receipt["designation_id"]:
            raise PermissionError("No matching first-owner designation")
        designation = records[owner["designation_id"]]
        if (
            designation["issuer"] != actor.actor_issuer
            or designation["login"]["recipient"] != receipt["actor"]
            or designation["login"]["tenant_id"] != str(service.tenant_id)
        ):
            raise PermissionError(
                "Only the designated identity in the admitted tenant can accept"
            )
        if owner.get("acceptance_id") or _history(service, group):
            raise RevisionConflict(
                "First-owner setup has already closed for this tenant"
            )
        result.update(_grant_admin(service, actor.actor_issuer, receipt["recipient"]))
        owner["acceptance_id"] = key
    else:
        raise ValueError("Unknown administrator operation")
    records[key] = result
    apply_guarded_fields(
        service.session,
        group,
        {"json_addl": payload},
        expected_revision=group.record_revision,
    )
    return {**result, "replayed": False}


def record_appointment(actor, receipt):
    tenant = UUID(receipt["tenant_id"])
    with database_session(actor=actor, tenant_id=tenant) as session:
        service = native_authorization(session, tenant_id=tenant)
        result = _apply(service, actor, receipt)
        session.commit()
        return result


def current_native_admin(service, actor, email):
    current = service.resolve_identity(
        issuer=actor.actor_issuer, subject=actor.actor_subject, email=email
    )
    if current.email != email or Role.ADMIN.value not in current.roles:
        raise PermissionError(
            "A current native Bloom administrator in this tenant is required"
        )
    return current
