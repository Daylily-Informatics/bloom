"""Explicit Bloom tenant membership and API credentials on native TapDB objects.

Authentication establishes a provider identity. Persisted tenant-scoped native
membership establishes access; provider groups and roles never create grants.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from daylily_tapdb.audit import query_audit_trail
from daylily_tapdb.factory import IdentityScope, InstanceFactory
from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.revisions import apply_guarded_fields, lock_records
from daylily_tapdb.templates.manager import TemplateManager
from sqlalchemy import select

from bloom_lims.auth.rbac import (
    API_ACCESS_GROUP,
    BLOOM_ADMIN_GROUP,
    BLOOM_AUDITOR_GROUP,
    BLOOM_CLINICAL_GROUP,
    BLOOM_READONLY_GROUP,
    BLOOM_READWRITE_GROUP,
    BLOOM_RND_GROUP,
    ENABLE_ATLAS_API_GROUP,
    ENABLE_URSA_API_GROUP,
    KAHLO_GROUP,
    NATIVE_DAG_READER_GROUP,
    Role,
    constrain_roles_by_scope,
    effective_permissions,
)
from bloom_lims.auth.workforce import workforce_email

PRINCIPAL_TEMPLATE = "actor/user/system/1.0"
GROUP_TEMPLATE = "actor/group/bloom-access/2.1"
CREDENTIAL_TEMPLATE = "actor/api-credential/bloom/2.1"
MEMBERSHIP = "authorization_member"
CREDENTIAL_OWNER = "credential_for"
TOKEN_PREFIX = "blm_"
ROLE_GROUPS = {
    BLOOM_READONLY_GROUP: Role.READ_ONLY.value,
    BLOOM_READWRITE_GROUP: Role.READ_WRITE.value,
    BLOOM_ADMIN_GROUP: Role.ADMIN.value,
}
SYSTEM_GROUP_CODES = tuple(ROLE_GROUPS) + (
    BLOOM_RND_GROUP,
    BLOOM_CLINICAL_GROUP,
    BLOOM_AUDITOR_GROUP,
    API_ACCESS_GROUP,
    ENABLE_ATLAS_API_GROUP,
    ENABLE_URSA_API_GROUP,
    NATIVE_DAG_READER_GROUP,
    KAHLO_GROUP,
)


def props(obj):
    return (obj.json_addl or {}).get("properties", {})


def identity_key(issuer, subject):
    if not issuer or not subject:
        raise ValueError("Provider issuer and subject are required")
    encoded = json.dumps([issuer, subject], separators=(",", ":")).encode()
    return "bloom.principal/v2:" + hashlib.sha256(encoded).hexdigest()


def token_tenant(token, *, prefix=TOKEN_PREFIX):
    parts = token.split("_")
    if (
        len(parts) != 3
        or parts[0] + "_" != prefix
        or len(parts[1]) != 32
        or len(parts[2]) != 64
    ):
        raise PermissionError("Malformed Bloom API credential")
    try:
        tenant = UUID(hex=parts[1])
        bytes.fromhex(parts[2])
    except ValueError as exc:
        raise PermissionError("Malformed Bloom API credential") from exc
    return tenant


@dataclass(frozen=True)
class ResolvedIdentity:
    tenant_id: UUID
    principal_euid: str
    email: str
    actor_issuer: str
    actor_subject: str
    roles: list[str]
    groups: list[str]
    permissions: list[str]

    def payload(self):
        result = asdict(self)
        result["tenant_id"] = str(self.tenant_id)
        return result


class NativeAuthorization:
    """No implicit provisioning, commits, connections or cross-tenant lookup."""

    def __init__(
        self, session, *, tenant_id: UUID, domain_code: str, owner_repo_name: str
    ):
        if (
            not isinstance(tenant_id, UUID)
            or tenant_id.int == 0
            or not domain_code
            or not owner_repo_name
        ):
            raise ValueError("Explicit tenant, domain and issuance owner are required")
        self.session, self.tenant_id = session, tenant_id
        self.domain_code, self.owner_repo_name = domain_code, owner_repo_name
        self.factory = InstanceFactory(TemplateManager(), domain_code=domain_code)

    def _scope(self, model):
        return (
            model.tenant_id == self.tenant_id,
            model.domain_code == self.domain_code,
            model.issuer_app_code == self.owner_repo_name,
            model.is_deleted.is_(False),
        )

    def _query(self, code):
        category, kind, subtype, version = code.split("/")
        return select(generic_instance).where(
            *self._scope(generic_instance),
            generic_instance.category == category,
            generic_instance.type == kind,
            generic_instance.subtype == subtype,
            generic_instance.version == version,
        )

    def _object(self, euid, code):
        obj = self.session.scalar(
            self._query(code).where(generic_instance.euid == euid)
        )
        if obj is None:
            raise LookupError("Native identity is absent from the requested tenant")
        return obj

    def _claim(self, code, key, name, properties):
        if not self.session.in_transaction():
            self.session.begin()
        return self.factory.claim_instance_by_identity(
            self.session,
            template_code=code,
            identity_key=key,
            name=name,
            scope=IdentityScope.TENANT,
            tenant_id=self.tenant_id,
            properties=properties,
            create_children=False,
        )

    def _memberships(self, principal):
        return self.session.scalars(
            select(generic_instance_lineage).where(
                *self._scope(generic_instance_lineage),
                generic_instance_lineage.child_instance_uid == principal.uid,
                generic_instance_lineage.relationship_type == MEMBERSHIP,
            )
        ).all()

    def resolve_principal(self, principal_euid, *, allow_graph=False):
        principal = self._object(principal_euid, PRINCIPAL_TEMPLATE)
        data = props(principal)
        if data.get("is_active") is not True or principal.bstatus in {
            "inactive",
            "disabled",
            "deleted",
        }:
            raise PermissionError("Native Bloom principal is inactive")
        groups = []
        for edge in self._memberships(principal):
            group = self._object(edge.parent_instance.euid, GROUP_TEMPLATE)
            if props(group).get("is_active") is True:
                groups.append(props(group)["group_code"])
        groups = sorted(set(groups))
        roles = sorted({ROLE_GROUPS[group] for group in groups if group in ROLE_GROUPS})
        if KAHLO_GROUP in groups:
            if not allow_graph or groups != [KAHLO_GROUP]:
                raise PermissionError(
                    "The Kahlo graph principal has no business API or browser access"
                )
        elif not roles:
            raise PermissionError(
                "No active native Bloom role membership for this tenant"
            )
        issuer, subject = data.get("identity_issuer"), data.get("identity_subject")
        if not issuer or not subject:
            raise PermissionError("Native principal has no explicit provider binding")
        return ResolvedIdentity(
            self.tenant_id,
            principal.euid,
            data.get("email") or "",
            issuer,
            subject,
            roles,
            groups,
            sorted(effective_permissions(roles)),
        )

    def resolve_identity(self, *, issuer, subject, email):
        principal = self.session.scalar(
            self._query(PRINCIPAL_TEMPLATE).where(
                generic_instance.identity_key == identity_key(issuer, subject)
            )
        )
        if principal is None:
            raise PermissionError(
                "No provisioned native membership for the verified identity and tenant"
            )
        resolved = self.resolve_principal(principal.euid)
        if (resolved.actor_issuer, resolved.actor_subject) != (issuer, subject):
            raise PermissionError(
                "Native principal provider binding differs from verified identity"
            )
        return resolved

    def provision_identity(self, *, issuer, subject, email, name, groups):
        """Explicit operator/admin operation, never called by sign-in or reads."""
        resolved, _ = self.grant_identity(
            issuer=issuer, subject=subject, email=email, name=name, groups=groups
        )
        return resolved

    def provision_receipt(self, **intent):
        """Use the same owner receipt for CLI and authorized API provisioning."""
        principal, memberships = self.grant_identity(**intent)
        if principal.groups == [KAHLO_GROUP]:
            return {
                "service_id": "kahlo",
                "tenant_id": str(self.tenant_id),
                "state": "enrolled",
                **memberships[0],
            }
        return principal.payload()

    def grant_identity(self, *, issuer, subject, email, name, groups):
        """Return both the authorized principal and the actual native membership receipts."""
        from bloom_lims.auth.kahlo import enroll, registered_binding

        if KAHLO_GROUP in groups:
            if groups != [KAHLO_GROUP]:
                raise PermissionError(
                    "Kahlo requires a dedicated graph-only membership"
                )
            membership = enroll(
                self, issuer=issuer, subject=subject, name=name, email=email
            )
            return self.resolve_principal(
                membership["principal_euid"], allow_graph=True
            ), [membership]
        binding = registered_binding()
        if (
            binding
            and self.tenant_id == binding.tenant_id
            and (issuer, subject) == (binding.issuer, binding.subject)
        ):
            raise PermissionError(
                "The registered Kahlo binding cannot provision a Bloom user"
            )
        email = workforce_email(email)
        if not name or not groups or set(groups) - set(SYSTEM_GROUP_CODES):
            raise ValueError(
                "Email, name and explicit known Bloom group codes are required"
            )
        claim = self._claim(
            PRINCIPAL_TEMPLATE,
            identity_key(issuer, subject),
            name,
            {
                "login_identifier": f"{subject}:{self.tenant_id.hex}",
                "email": email,
                "display_name": name,
                "role": "user",
                "is_active": True,
                "identity_issuer": issuer,
                "identity_subject": subject,
            },
        )
        principal = claim.instance
        if (
            props(principal).get("identity_issuer"),
            props(principal).get("identity_subject"),
        ) != (issuer, subject):
            raise ValueError("Existing principal has a conflicting provider binding")
        for group_code in SYSTEM_GROUP_CODES:
            if group_code == KAHLO_GROUP:
                continue
            self._claim(
                GROUP_TEMPLATE,
                "bloom.group/v2:" + group_code,
                group_code,
                {"group_code": group_code, "is_active": True},
            )
        memberships = [
            self.add_membership(principal.euid, group_code) for group_code in groups
        ]
        return self.resolve_principal(principal.euid), memberships

    def groups(self):
        rows = self.session.scalars(
            self._query(GROUP_TEMPLATE).order_by(generic_instance.name)
        ).all()
        return [
            {
                "euid": row.euid,
                "group_code": props(row)["group_code"],
                "name": row.name,
                "record_revision": row.record_revision,
                "is_active": props(row)["is_active"],
            }
            for row in rows
        ]

    def members(self, group_code):
        group = self._group(group_code)
        edges = self.session.scalars(
            select(generic_instance_lineage).where(
                *self._scope(generic_instance_lineage),
                generic_instance_lineage.parent_instance_uid == group.uid,
                generic_instance_lineage.relationship_type == MEMBERSHIP,
            )
        ).all()
        return [
            {
                "user_id": edge.child_instance.euid,
                "membership_euid": edge.euid,
                "record_revision": edge.record_revision,
                "group_code": group_code,
            }
            for edge in edges
        ]

    def _group(self, group_code):
        if group_code not in SYSTEM_GROUP_CODES:
            raise ValueError("Unknown canonical Bloom group")
        group = self.session.scalar(
            self._query(GROUP_TEMPLATE).where(
                generic_instance.identity_key == "bloom.group/v2:" + group_code
            )
        )
        if group is None or props(group).get("is_active") is not True:
            raise LookupError("The requested native group has not been provisioned")
        return group

    def add_membership(self, principal_euid, group_code):
        principal, group = (
            self._object(principal_euid, PRINCIPAL_TEMPLATE),
            self._group(group_code),
        )
        from bloom_lims.auth.kahlo import registered_binding

        lock_records(self.session, [principal, group])
        binding = registered_binding()
        registered = (
            binding
            and self.tenant_id == binding.tenant_id
            and principal.identity_key == identity_key(binding.issuer, binding.subject)
        )
        if group_code == KAHLO_GROUP:
            if (
                not registered
                or props(principal).get("is_active") is not True
                or principal.bstatus in {"inactive", "disabled", "deleted"}
                or any(
                    edge.parent_instance_uid != group.uid
                    for edge in self._memberships(principal)
                )
            ):
                raise PermissionError(
                    "Only the existing dedicated Kahlo service may receive this grant"
                )
        else:
            if registered or any(
                props(row.parent_instance).get("group_code") == KAHLO_GROUP
                for row in self._memberships(principal)
            ):
                raise PermissionError(
                    "The Kahlo reader cannot receive business API memberships"
                )
            workforce_email(props(principal).get("email"))
        edge = self.session.scalar(
            select(generic_instance_lineage).where(
                generic_instance_lineage.tenant_id == self.tenant_id,
                generic_instance_lineage.domain_code == self.domain_code,
                generic_instance_lineage.issuer_app_code == self.owner_repo_name,
                generic_instance_lineage.parent_instance_uid == group.uid,
                generic_instance_lineage.child_instance_uid == principal.uid,
                generic_instance_lineage.relationship_type == MEMBERSHIP,
            )
        )
        if edge is None:
            edge = self.factory.link_instances(
                self.session, group, principal, MEMBERSHIP
            )
        elif edge.is_deleted:
            apply_guarded_fields(
                self.session,
                edge,
                {"is_deleted": False},
                expected_revision=edge.record_revision,
            )
        return {
            "membership_euid": edge.euid,
            "record_revision": edge.record_revision,
            "principal_euid": principal.euid,
            "group_code": group_code,
        }

    def remove_membership(self, principal_euid, group_code, *, expected_revision):
        principal, group = (
            self._object(principal_euid, PRINCIPAL_TEMPLATE),
            self._group(group_code),
        )
        lock_records(self.session, [principal, group])
        edges = [
            edge
            for edge in self._memberships(principal)
            if edge.parent_instance_uid == group.uid
        ]
        if len(edges) != 1:
            raise LookupError("Active native group membership is missing or ambiguous")
        apply_guarded_fields(
            self.session,
            edges[0],
            {"is_deleted": True},
            expected_revision=expected_revision,
        )
        return {
            "membership_euid": edges[0].euid,
            "record_revision": edges[0].record_revision,
            "is_active": False,
        }

    def _credential_owner_object(self, credential):
        edges = self.session.scalars(
            select(generic_instance_lineage).where(
                *self._scope(generic_instance_lineage),
                generic_instance_lineage.child_instance_uid == credential.uid,
                generic_instance_lineage.relationship_type == CREDENTIAL_OWNER,
            )
        ).all()
        if len(edges) != 1:
            raise PermissionError(
                "Credential requires exactly one active native owner relationship"
            )
        return self._object(edges[0].parent_instance.euid, PRINCIPAL_TEMPLATE)

    def _credential_owner(self, credential):
        return self.resolve_principal(self._credential_owner_object(credential).euid)

    def issue_token(
        self,
        *,
        owner_euid,
        actor: ResolvedIdentity,
        name,
        scope,
        expires_in_days,
        note=None,
    ):
        from bloom_lims.auth.kahlo import KAHLO_PREFIX, require_owner

        owner = self.resolve_principal(owner_euid, allow_graph=True)
        audience = {}
        prefix = TOKEN_PREFIX
        if owner.groups == [KAHLO_GROUP]:
            if Role.ADMIN.value not in actor.roles or scope != "internal_ro":
                raise PermissionError(
                    "Only a native administrator can issue a read-only Kahlo credential"
                )
            membership = require_owner(self, owner_euid)
            prefix = KAHLO_PREFIX
            audience = {
                "audience": "kahlo",
                "grant_revision": membership.record_revision,
            }
        else:
            workforce_email(owner.email)
            if (
                actor.principal_euid != owner_euid
                and Role.ADMIN.value not in actor.roles
            ):
                raise PermissionError(
                    "Only an administrator may issue another principal a credential"
                )
            if (
                Role.ADMIN.value not in actor.roles
                and API_ACCESS_GROUP not in actor.groups
            ):
                raise PermissionError("API_ACCESS membership is required")
            if not constrain_roles_by_scope(
                owner.roles, scope
            ) or not constrain_roles_by_scope(actor.roles, scope):
                raise PermissionError(
                    "Credential scope is not supported by both owner and issuer"
                )
            allowed = {
                "READ_ONLY": {"internal_ro"},
                "READ_WRITE": {"internal_ro", "internal_rw"},
                "ADMIN": {"internal_ro", "internal_rw", "admin"},
            }
            if not any(scope in allowed[role] for role in owner.roles) or not any(
                scope in allowed[role] for role in actor.roles
            ):
                raise PermissionError("Credential scope exceeds native role membership")
        if not 1 <= expires_in_days <= 3650 or not name:
            raise ValueError("Explicit name and validity of 1–3650 days are required")
        plaintext = f"{prefix}{self.tenant_id.hex}_{secrets.token_hex(32)}"
        digest = hashlib.sha256(plaintext.encode()).hexdigest()
        credential = self._claim(
            CREDENTIAL_TEMPLATE,
            "bloom.credential/v2:" + digest,
            name,
            {
                "token_hash": digest,
                "display_prefix": plaintext[:12],
                "scope": scope,
                "status": "ACTIVE",
                "expires_at": (
                    datetime.now(timezone.utc) + timedelta(days=expires_in_days)
                ).isoformat(),
                "note": note,
                **audience,
            },
        ).instance
        self.factory.link_instances(
            self.session,
            self._object(owner_euid, PRINCIPAL_TEMPLATE),
            credential,
            CREDENTIAL_OWNER,
        )
        return {
            "plaintext_token": plaintext,
            "token": self.credential_payload(credential),
            "message": "Store this credential now; it is not retrievable later.",
        }

    def credential_payload(self, credential):
        data = props(credential)
        owner = self._credential_owner_object(credential)
        return {
            "token_id": credential.euid,
            "user_id": owner.euid,
            "tenant_id": str(self.tenant_id),
            "token_name": credential.name,
            "token_prefix": data["display_prefix"],
            "scope": data["scope"],
            **({"audience": data["audience"]} if "audience" in data else {}),
            "status": data["status"],
            "expires_at": data["expires_at"],
            "created_at": credential.created_dt.isoformat(),
            "record_revision": credential.record_revision,
            "note": data.get("note"),
        }

    def credentials(self, *, owner_euid=None):
        result = []
        for credential in self.session.scalars(
            self._query(CREDENTIAL_TEMPLATE).order_by(
                generic_instance.created_dt.desc()
            )
        ).all():
            data = self.credential_payload(credential)
            if owner_euid is None or data["user_id"] == owner_euid:
                result.append(data)
        return result

    def _active_credential(self, token, prefix):
        if token_tenant(token, prefix=prefix) != self.tenant_id:
            raise PermissionError("Credential routing tenant differs from native scope")
        digest = hashlib.sha256(token.encode()).hexdigest()
        credential = self.session.scalar(
            self._query(CREDENTIAL_TEMPLATE).where(
                generic_instance.identity_key == "bloom.credential/v2:" + digest
            )
        )
        if credential is None or not hmac.compare_digest(
            props(credential)["token_hash"], digest
        ):
            raise PermissionError("Unknown Bloom API credential")
        data = props(credential)
        expiry = datetime.fromisoformat(data["expires_at"])
        if (
            expiry.tzinfo is None
            or expiry <= datetime.now(timezone.utc)
            or data["status"] != "ACTIVE"
        ):
            raise PermissionError("Bloom API credential is expired or revoked")
        return credential

    def validate_graph_token(self, token):
        from bloom_lims.auth.kahlo import KAHLO_PREFIX, require_owner

        credential = self._active_credential(token, KAHLO_PREFIX)
        data = props(credential)
        if data.get("audience") != "kahlo" or data.get("scope") != "internal_ro":
            raise PermissionError("A dedicated Kahlo graph reader is required")
        owner = self._credential_owner_object(credential)
        membership = require_owner(self, owner.euid)
        if membership.record_revision != data.get("grant_revision"):
            raise PermissionError(
                "The Kahlo membership changed after credential issuance"
            )
        return credential.euid

    def validate_token(self, token):
        credential = self._active_credential(token, TOKEN_PREFIX)
        data = props(credential)
        if "audience" in data:
            raise PermissionError(
                "A dedicated graph credential cannot access the business API"
            )
        owner = self._credential_owner(credential)
        if API_ACCESS_GROUP not in owner.groups and Role.ADMIN.value not in owner.roles:
            raise PermissionError(
                "Credential owner no longer has API_ACCESS membership"
            )
        roles = constrain_roles_by_scope(owner.roles, data["scope"])
        if not roles:
            raise PermissionError("Credential owner no longer has the required role")
        return owner, credential.euid, data["scope"], roles

    def revoke_token(self, euid, *, actor: ResolvedIdentity, expected_revision, reason):
        credential = self._object(euid, CREDENTIAL_TEMPLATE)
        owner = self._credential_owner_object(credential)
        if owner.euid != actor.principal_euid and Role.ADMIN.value not in actor.roles:
            raise PermissionError(
                "Only the credential owner or an administrator may revoke it"
            )
        if not reason:
            raise ValueError("Revocation reason is required")
        lock_records(self.session, [credential])
        payload = deepcopy(credential.json_addl)
        payload["properties"].update(
            status="REVOKED",
            revoked_at=datetime.now(timezone.utc).isoformat(),
            revocation_reason=reason,
        )
        apply_guarded_fields(
            self.session,
            credential,
            {"json_addl": payload},
            expected_revision=expected_revision,
        )
        return self.credential_payload(credential)

    def credential_usage(self, euid, *, actor: ResolvedIdentity, limit=100):
        credential = self._object(euid, CREDENTIAL_TEMPLATE)
        owner = self._credential_owner_object(credential)
        if owner.euid != actor.principal_euid and Role.ADMIN.value not in actor.roles:
            raise PermissionError(
                "Credential usage belongs to its owner or an administrator"
            )
        entries = query_audit_trail(
            self.session,
            actor_subject=euid,
            domain_code=self.domain_code,
            issuer_app_code=self.owner_repo_name,
            limit=limit,
        )
        return [
            {
                "audit_euid": item.audit_euid,
                "object_euid": item.euid,
                "changed_at": item.changed_at.isoformat(),
                "operation_type": item.operation_type,
                "attribution": item.attribution,
            }
            for item in entries
        ]


def native_authorization(session, *, tenant_id):
    return NativeAuthorization(
        session,
        tenant_id=tenant_id,
        domain_code=session.info["domain_code"],
        owner_repo_name=session.info["owner_repo_name"],
    )


def resolve_verified_identity(*, issuer, subject, tenant_id, email):
    from bloom_lims.attribution import current_attribution
    from bloom_lims.native_runtime import database_session

    actor = current_attribution()
    if actor is None or (actor.actor_issuer, actor.actor_subject) != (issuer, subject):
        raise PermissionError(
            "Verified native actor attribution must precede membership resolution"
        )
    with database_session(actor=actor, tenant_id=tenant_id) as session:
        identity = native_authorization(session, tenant_id=tenant_id).resolve_identity(
            issuer=issuer, subject=subject, email=email
        )
        if not email or identity.email.strip().lower() != email.strip().lower():
            raise PermissionError(
                "Verified email differs from the provisioned native principal"
            )
        return identity
