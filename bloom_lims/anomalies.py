from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from daylily_tapdb import require_seeded_templates
from daylily_tapdb.factory import InstanceFactory
from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.revisions import apply_guarded_fields
from daylily_tapdb.templates import TemplateManager
from sqlalchemy import select
from sqlalchemy.orm import Session

from bloom_lims.config import get_settings
from bloom_lims.observability import SERVICE_NAME

ANOMALY_TEMPLATE_CODE = "data/service-anomaly/bloom/2.1/"
ANOMALY_PREFIX = "BG"


@dataclass(frozen=True)
class AnomalyRecord:
    id: str
    service: str
    environment: str
    category: str
    severity: str
    fingerprint: str
    summary: str
    first_seen_at: str
    last_seen_at: str
    occurrence_count: int
    redacted_context: dict[str, Any]
    source_view_url: str


def redact_context(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if lowered in {
                "authorization",
                "cookie",
                "set-cookie",
                "token",
                "secret",
                "password",
            }:
                redacted[str(key)] = "[redacted]"
            else:
                redacted[str(key)] = redact_context(item)
        return redacted
    if isinstance(value, list):
        return [redact_context(item) for item in value]
    if isinstance(value, str):
        text = value
        for prefix in ("/documents/", "/patients/", "/subjects/"):
            if prefix in text:
                head, _, tail = text.partition(prefix)
                parts = tail.split("/", 1)
                if parts and parts[0].isdigit():
                    suffix = f"/{parts[1]}" if len(parts) > 1 else ""
                    text = f"{head}{prefix}{{id}}{suffix}"
        if "select " in text.lower():
            return "[redacted-sql]"
        return text
    return value


class TapdbAnomalyRepository:
    def __init__(self, db: Session):
        self.db = db
        self.domain_code = self.db.info["domain_code"]
        self.owner_repo_name = self.db.info["owner_repo_name"]
        self.tenant_id = self.db.info["tenant_id"]
        self.templates = TemplateManager()
        self.factory = InstanceFactory(
            self.templates,
            domain_code=self.domain_code,
        )
        self._templates_ready = False

    def record(
        self,
        *,
        category: str,
        severity: str,
        fingerprint: str,
        summary: str,
        redacted_context: dict[str, Any] | None = None,
    ) -> AnomalyRecord:
        self._ensure_templates()
        now = datetime.now(UTC).isoformat()
        environment = get_settings().deployment.name
        context = redact_context(redacted_context or {})
        existing = self._find_existing(
            category=category,
            severity=severity,
            fingerprint=fingerprint,
            environment=environment,
        )
        if existing is None:
            instance = self.factory.create_instance(
                session=self.db,
                template_code=ANOMALY_TEMPLATE_CODE,
                name=summary[:120],
                tenant_id=self.tenant_id,
                properties={
                    "service": SERVICE_NAME,
                    "environment": environment,
                    "category": category,
                    "severity": severity,
                    "fingerprint": fingerprint,
                    "summary": summary,
                    "first_seen_at": now,
                    "last_seen_at": now,
                    "occurrence_count": 1,
                    "redacted_context": context,
                },
            )
        else:
            props = self._props(existing)
            props["summary"] = summary
            props["last_seen_at"] = now
            props["occurrence_count"] = int(props.get("occurrence_count") or 0) + 1
            props["redacted_context"] = context
            self._write_props(existing, props)
            instance = existing
        self.db.commit()
        return self._to_record(instance)

    def list(self, *, skip: int = 0, limit: int = 100) -> list[AnomalyRecord]:
        self._ensure_templates()
        last_seen = generic_instance.json_addl["properties"]["last_seen_at"].as_string()
        stmt = (
            self._scoped_instances()
            .order_by(
                last_seen.desc().nulls_last(),
                generic_instance.created_dt.desc(),
                generic_instance.uid.desc(),
            )
            .offset(skip)
            .limit(limit)
        )
        return [self._to_record(instance) for instance in self.db.scalars(stmt)]

    def get(self, anomaly_id: str) -> AnomalyRecord | None:
        self._ensure_templates()
        instance = self.db.scalar(
            self._scoped_instances().where(generic_instance.euid == anomaly_id)
        )
        return self._to_record(instance) if instance is not None else None

    def record_db_probe_failure(
        self, *, detail: str, latency_ms: float
    ) -> AnomalyRecord:
        return self.record(
            category="database",
            severity="error",
            fingerprint=f"db:{hash(detail)}",
            summary="Bloom database probe failed",
            redacted_context={
                "detail": detail,
                "latency_ms": round(float(latency_ms), 3),
            },
        )

    def _ensure_templates(self) -> None:
        if self._templates_ready:
            return
        require_seeded_templates(
            self.db,
            [(ANOMALY_TEMPLATE_CODE, ANOMALY_PREFIX)],
            app_name="Bloom",
            domain_code=self.domain_code,
            template_manager=self.templates,
        )
        self._templates_ready = True

    def _find_existing(
        self,
        *,
        category: str,
        severity: str,
        fingerprint: str,
        environment: str,
    ) -> generic_instance | None:
        props = generic_instance.json_addl["properties"]
        stmt = (
            self._scoped_instances()
            .where(
                props["category"].as_string() == category,
                props["severity"].as_string() == severity,
                props["fingerprint"].as_string() == fingerprint,
                props["environment"].as_string() == environment,
            )
            .order_by(generic_instance.created_dt.desc(), generic_instance.uid.desc())
            .limit(1)
        )
        return self.db.scalar(stmt)

    def _scoped_instances(self):
        category, type_name, subtype, version = ANOMALY_TEMPLATE_CODE.strip("/").split(
            "/"
        )
        return select(generic_instance).where(
            generic_instance.domain_code == self.domain_code,
            generic_instance.issuer_app_code == self.owner_repo_name,
            generic_instance.tenant_id == self.tenant_id,
            generic_instance.category == category,
            generic_instance.type == type_name,
            generic_instance.subtype == subtype,
            generic_instance.version == version,
            generic_instance.is_deleted.is_(False),
        )

    def _props(self, instance: generic_instance) -> dict[str, Any]:
        return deepcopy((instance.json_addl or {}).get("properties", {}))

    def _write_props(
        self, instance: generic_instance, properties: dict[str, Any]
    ) -> None:
        payload = deepcopy(instance.json_addl or {})
        payload["properties"] = properties
        apply_guarded_fields(
            self.db,
            instance,
            {"json_addl": payload},
            expected_revision=instance.record_revision,
        )

    def _to_record(self, instance: generic_instance) -> AnomalyRecord:
        props = self._props(instance)
        return AnomalyRecord(
            id=str(instance.euid),
            service=props["service"],
            environment=props["environment"],
            category=str(props.get("category") or "unknown"),
            severity=str(props.get("severity") or "unknown"),
            fingerprint=str(props.get("fingerprint") or ""),
            summary=str(props.get("summary") or ""),
            first_seen_at=str(props.get("first_seen_at") or ""),
            last_seen_at=str(props.get("last_seen_at") or ""),
            occurrence_count=_safe_int(props.get("occurrence_count")),
            redacted_context=_safe_redacted_context(props.get("redacted_context")),
            source_view_url=f"/objects/{instance.euid}",
        )


def _safe_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _safe_redacted_context(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if value is None:
        return {}
    if isinstance(value, str) and not value.strip():
        return {}
    if isinstance(value, (list, tuple)) and not value:
        return {}
    return {"value": redact_context(value)}
