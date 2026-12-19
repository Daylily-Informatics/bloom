"""Private Ekman transport. Both network steps take place outside Bloom transactions."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException


@dataclass(frozen=True)
class WorkflowInbox:
    url: str
    token: str = field(repr=False)

    @classmethod
    def for_action(cls, euid):
        try:
            origin = os.environ["BLOOM_EKMAN_WORKFLOW_ORIGIN"]
            path = Path(os.environ["BLOOM_EKMAN_WORKFLOW_TOKEN_FILE"])
            parsed = urlsplit(origin)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.path
                or parsed.query
                or parsed.fragment
                or not path.is_absolute()
            ):
                raise ValueError
            token = path.read_text().strip()
            if not token or any(char.isspace() for char in token):
                raise ValueError
        except (KeyError, OSError, ValueError) as exc:
            raise HTTPException(
                503, "The private Ekman workflow client is unavailable"
            ) from exc
        if euid in {".", ".."} or "/" in euid:
            raise HTTPException(422, "Supply a single workflow action identifier")
        return cls(origin + "/api/v2/workflows/inbox/" + quote(euid, safe=""), token)

    def _headers(self):
        return {
            "X-DAYLILY-Service-ID": "bloom",
            "Authorization": "Bearer " + self.token,
        }

    def read(self):
        try:
            response = httpx.get(
                self.url,
                headers=self._headers(),
                trust_env=False,
                follow_redirects=False,
            )
            if not response.is_success:
                status = 403 if response.status_code in {401, 403, 404} else 503
                raise HTTPException(
                    status, "Ekman could not authorize this supplemental request"
                )
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError
            return result
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(503, "The workflow action is unavailable") from exc

    def acknowledge(self, result):
        receipt = {
            "service": "bloom",
            "object_kind": "pooling-demand",
            "euid": result["demand_euid"],
            "tenant_id": result["tenant_id"],
            "target_euid_spec_version": result["operation_receipt_euid_spec_version"],
            "revision": result["operation_id"],
        }
        try:
            response = httpx.post(
                self.url,
                headers={**self._headers(), "Idempotency-Key": result["operation_id"]},
                json={"status": "completed", "result": "requested", "receipt": receipt},
                trust_env=False,
                follow_redirects=False,
            )
        except httpx.HTTPError:
            return {
                "status": "pending",
                "receipt": receipt,
                "reason": "workflow_unavailable",
            }
        if not response.is_success:
            return {
                "status": "pending",
                "receipt": receipt,
                "reason": "workflow_rejected",
                "http_status": response.status_code,
            }
        return {"status": "completed", "receipt": receipt}
