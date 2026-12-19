"""Native enrollment of the one registered Kahlo service in its selected tenant."""

from __future__ import annotations

import os
from dataclasses import dataclass
from uuid import UUID

from daylily_tapdb.models.instance import generic_instance

from bloom_lims.auth.native import (
    GROUP_TEMPLATE,
    PRINCIPAL_TEMPLATE,
    identity_key,
    props,
)
from bloom_lims.auth.rbac import KAHLO_GROUP

KAHLO_PREFIX = "blmgraph_"


@dataclass(frozen=True)
class KahloBinding:
    tenant_id: UUID
    issuer: str
    subject: str


def registered_binding() -> KahloBinding | None:
    keys = (
        "BLOOM_KAHLO_DAG_TENANT_ID",
        "BLOOM_KAHLO_DAG_ISSUER",
        "BLOOM_KAHLO_DAG_SUBJECT",
    )
    if not any(key in os.environ for key in keys):
        return None
    try:
        tenant, issuer, subject = (os.environ[key] for key in keys)
        tenant_id = UUID(tenant)
        if (
            not tenant_id.int
            or str(tenant_id) != tenant
            or any(
                not field or field != field.strip() or not field.isprintable()
                for field in (issuer, subject)
            )
        ):
            raise ValueError
    except (KeyError, ValueError):
        raise ValueError(
            "Configure the exact registered Kahlo service issuer, subject and tenant"
        ) from None
    return KahloBinding(tenant_id, issuer, subject)


def _principal(service):
    binding = registered_binding()
    if binding is None or service.tenant_id != binding.tenant_id:
        raise PermissionError("Kahlo graph access is not configured for this tenant")
    principal = service.session.scalar(
        service._query(PRINCIPAL_TEMPLATE).where(
            generic_instance.identity_key
            == identity_key(binding.issuer, binding.subject)
        )
    )
    if principal is None:
        raise LookupError(
            "Registered Kahlo service identity is absent from this tenant"
        )
    data = props(principal)
    if (
        data.get("identity_issuer") != binding.issuer
        or data.get("identity_subject") != binding.subject
        or data.get("is_active") is not True
        or principal.bstatus in {"inactive", "disabled", "deleted"}
    ):
        raise PermissionError("The registered Kahlo principal is not active")
    return principal


def _membership(service, principal):
    active = service._memberships(principal)
    if not active:
        return None
    if (
        len(active) != 1
        or active[0].parent_instance_uid != service._group(KAHLO_GROUP).uid
    ):
        raise PermissionError(
            "A Kahlo graph reader cannot have other native memberships"
        )
    return active[0]


def lookup(service):
    """Return no provider data, credential material, hashes or names."""
    result = {"service_id": "kahlo", "tenant_id": str(service.tenant_id)}
    binding = registered_binding()
    if binding is None or binding.tenant_id != service.tenant_id:
        return {**result, "state": "unconfigured"}
    try:
        principal = _principal(service)
    except LookupError:
        return {**result, "state": "absent"}
    result["principal_euid"] = principal.euid
    try:
        membership = _membership(service, principal)
    except (PermissionError, LookupError):
        return {**result, "state": "incompatible"}
    if membership is None:
        return {**result, "state": "unassigned"}
    return {
        **result,
        "state": "enrolled",
        "membership_euid": membership.euid,
        "record_revision": membership.record_revision,
        "group_code": KAHLO_GROUP,
    }


def enroll(service, *, issuer, subject, name, email):
    """An existing human admin assigns one role. This never creates a service identity."""
    principal = _principal(service)
    data = props(principal)
    if (issuer, subject, name, email) != (
        data["identity_issuer"],
        data["identity_subject"],
        principal.name,
        data.get("email"),
    ):
        raise PermissionError(
            "The supplied service identity differs from the registered Kahlo principal"
        )
    service._claim(
        GROUP_TEMPLATE,
        "bloom.group/v2:" + KAHLO_GROUP,
        KAHLO_GROUP,
        {"group_code": KAHLO_GROUP, "is_active": True},
    )
    return service.add_membership(principal.euid, KAHLO_GROUP)


def require_owner(service, owner_euid):
    principal = _principal(service)
    if principal.euid != owner_euid:
        raise PermissionError(
            "This credential is outside the registered Kahlo service scope"
        )
    edge = _membership(service, principal)
    if edge is None:
        raise PermissionError("No active native Kahlo graph grant")
    return edge
