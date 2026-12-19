"""Use Dewey's native exact-record and managed-upload operations inside DAYLILY."""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote


class ProviderUnavailable(Exception):
    """An owner operation could not complete. Preserve the proposal and attempt."""


def _json(response, action):
    if not response.is_success:
        raise ProviderUnavailable(f"{action} returned HTTP {response.status_code}")
    return response.json()


def _reference(record):
    if not isinstance(record, dict) or not record.get("euid_spec_version"):
        raise ProviderUnavailable(
            "Dewey did not declare the artifact EUID specification version"
        )
    return {
        "target_euid_spec_version": record["euid_spec_version"],
        "target_euid": record["artifact_euid"],
        "target_tenant_id": record["tenant_id"],
        "object_kind": "file",
        "revision": record["version_id"] or str(record["location_revision"]),
    }


def _save(path, value):
    temporary = path.with_suffix(".pending")
    with open(
        temporary, "w", opener=lambda name, flags: os.open(name, flags, 0o600)
    ) as handle:
        json.dump(value, handle)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


@dataclass(frozen=True)
class EvidenceStore:
    origin: str
    token: str
    journal: Path

    @property
    def auth(self):
        return {"Authorization": "Bearer " + self.token}

    def read_approval(self, client, expected):
        route = (
            self.origin + "/api/v1/records/" + quote(expected["target_euid"], safe="")
        )
        record = _json(client.get(route, headers=self.auth), "Dewey approval record")
        if (
            _reference(record) != expected
            or record.get("storage_kind") != "object"
            or record.get("storage_backend") != "s3"
        ):
            raise ProviderUnavailable(
                "Dewey approval file identity or pinned revision differs"
            )
        access = _json(
            client.post(route + "/access", headers=self.auth, json={}),
            "Dewey approval access",
        )
        if access.get("euid") != expected["target_euid"]:
            raise ProviderUnavailable(
                "Dewey did not return scoped access to its own approval file"
            )
        delivery = access.get("delivery")
        if delivery == "private_gateway":
            receipt = access.get("receipt_euid")
            if not isinstance(receipt, str) or not receipt:
                raise ProviderUnavailable(
                    "Dewey returned no private download receipt for the approval file"
                )
            download = (
                self.origin + "/api/v1/storage/downloads/" + quote(receipt, safe="")
            )
            if access.get("url") != download:
                raise ProviderUnavailable(
                    "Dewey's approval download must use its configured origin and issued receipt"
                )
            return _json(
                client.get(download, headers=self.auth, follow_redirects=False),
                "Dewey approval content",
            )
        if delivery == "presigned_s3":
            return _json(
                client.get(access["url"], follow_redirects=False),
                "Dewey approval content",
            )
        raise ProviderUnavailable(
            "Dewey did not return supported single-file delivery for the approval"
        )

    def publish(self, client, proposal_euid, evaluation_id, packet):
        # These are private checkpoints for a native three-operation upload. The dataset, rule
        # and result determine its immutable content; Dewey and Bloom own the completed records.
        key = evaluation_id.rsplit("/", 1)[-1]
        state_path = self.journal / (key + ".json")
        with (self.journal / (key + ".lock")).open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            state = json.loads(state_path.read_text()) if state_path.exists() else {}
            if "evidence" in state:
                evidence = state["evidence"]
                if not isinstance(evidence, dict) or not evidence.get(
                    "target_euid_spec_version"
                ):
                    raise ProviderUnavailable(
                        "The saved Dewey evidence has no owner-declared EUID specification "
                        "version. Reconcile the original file with Dewey before resuming."
                    )
                return evidence
            endpoint = self.origin + "/api/v1/artifacts/upload-sessions"
            if not state:
                headers = {**self.auth, "Idempotency-Key": evaluation_id + ":begin"}
                descriptor = {
                    "original_filename": key + ".json",
                    "content_type": "application/json",
                    "artifact_type": "pool_index_rule_evaluation",
                    "producer_system": "bloom",
                    "producer_object_euid": proposal_euid,
                    "metadata": {"evaluation_id": evaluation_id},
                }
                upload = _json(
                    client.post(endpoint, headers=headers, json=descriptor),
                    "Dewey evidence begin",
                )
                state = {"phase": "ready", "upload": upload}
                _save(state_path, state)
            upload = state["upload"]
            finish = (
                endpoint + "/" + quote(upload["upload_token"], safe="") + "/complete"
            )
            headers = {**self.auth, "Idempotency-Key": evaluation_id + ":complete"}
            if state["phase"] == "upload_outcome_unknown":
                # Resume a lost object PUT with the owner's completion operation first.
                recovered = client.post(finish, headers=headers, json={})
                if recovered.is_success:
                    evidence = _reference(recovered.json())
                    _save(state_path, {"evidence": evidence})
                    return evidence
                if recovered.status_code != 404:
                    raise ProviderUnavailable(
                        f"Dewey upload recovery returned HTTP {recovered.status_code}"
                    )
                state["phase"] = "ready"
            if state["phase"] == "ready":
                state["phase"] = "upload_outcome_unknown"
                _save(state_path, state)
                body = json.dumps(
                    packet,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8")
                upload_response = client.request(
                    upload["upload_method"],
                    upload["upload_url"],
                    headers=upload["upload_headers"],
                    content=body,
                )
                if not upload_response.is_success:
                    raise ProviderUnavailable(
                        f"Dewey managed file upload returned HTTP {upload_response.status_code}"
                    )
                state["phase"] = "uploaded"
                _save(state_path, state)
            receipt = _json(
                client.post(finish, headers=headers, json={}),
                "Dewey evidence completion",
            )
            evidence = _reference(receipt)
            _save(state_path, {"evidence": evidence})
            return evidence
