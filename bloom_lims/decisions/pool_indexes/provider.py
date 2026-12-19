"""Invoke the approved internal Ekman rule on a frozen Bloom proposal."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from bloom_lims.domain.pool_policy import digest, proposal_approval
from bloom_lims.schemas.index_stock import LAB_POOL_RULE_SCOPE, EkmanPoolInvocation

from .publication import EvidenceStore, ProviderUnavailable

logger = logging.getLogger(__name__)


def _origin(value: str, service: str, domain: str) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path.strip("/")
        or not host.startswith(service + ".")
        or not domain
        or not host.endswith("." + domain)
    ):
        raise ProviderUnavailable(
            f"Configure an explicit {service} HTTPS origin under service_domain"
        )
    return value.rstrip("/")


def _private_path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise ProviderUnavailable(
            "Provider credential and journal paths must be absolute"
        )
    return path


@dataclass(frozen=True)
class Provider:
    bloom_origin: str
    bloom_token: str
    ekman_origin: str
    ekman_token: str
    store: EvidenceStore

    @classmethod
    def configured(cls, *, approval=None):
        path = os.environ.get("BLOOM_POOL_RULE_PROVIDER_CONFIG")
        if not path:
            raise ProviderUnavailable(
                "The pool rule provider transport is not configured"
            )
        try:
            spec = json.loads(_private_path(path).read_text())
            domain = spec["service_domain"]
            if not isinstance(domain, str):
                raise ProviderUnavailable("Configure the provider service_domain")
            domain = domain.strip().lower()
            bloom_token = _private_path(spec["bloom_bearer_file"]).read_text().strip()
            bearer_file = spec["dewey_bearer_file"]
            if approval:
                files = spec.get("dewey_approval_bearer_files", {})
                record = files.get(approval["target_euid"], {})
                if approval["revision"] in record:
                    bearer_file = record[approval["revision"]]
            dewey_token = _private_path(bearer_file).read_text().strip()
            ekman_token = _private_path(spec["ekman_bearer_file"]).read_text().strip()
            state = _private_path(spec["journal_directory"])
            if (
                not bloom_token
                or not dewey_token
                or not ekman_token
                or not state.is_dir()
            ):
                raise ProviderUnavailable(
                    "Configured provider credentials or journal are unavailable"
                )
            return cls(
                _origin(spec["bloom_origin"], "bloom", domain),
                bloom_token,
                _origin(spec["ekman_origin"], "ekman", domain),
                ekman_token,
                EvidenceStore(
                    _origin(spec["dewey_origin"], "dewey", domain), dewey_token, state
                ),
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProviderUnavailable(
                "The pool rule provider configuration is unavailable or invalid"
            ) from exc


def _approval(body, proposal, *, exact_proposal_required=False):
    if (
        not isinstance(body, dict)
        or body.get("schema") != "daylily.pool-rule-approval/v2"
        or body.get("status") != "approved"
        or body.get("policy_scope") != proposal["policy_scope"]
        or body.get("rule_pin") != proposal["rule_pin"]
        or body.get("project") != "dayhoff"
        or not isinstance(body.get("release_euid"), str)
        or not body["release_euid"].strip()
        or not isinstance(body.get("approved_by"), str)
        or not body["approved_by"].strip()
        or not isinstance(body.get("test_evidence"), list)
    ):
        return False
    if exact_proposal_required or "approved_proposals" in body:
        target = {
            "tenant_id": proposal["tenant_id"],
            "proposal_digest": proposal["proposal_digest"],
        }
        allowed = body.get("approved_proposals")
        if not isinstance(allowed, list) or target not in allowed:
            return False
    try:
        return (
            datetime.fromisoformat(body["approved_at"].replace("Z", "+00:00")).tzinfo
            is not None
        )
    except (KeyError, AttributeError, ValueError):
        return False


def _await(status, reason):
    return {"status": status, "provider_reason": reason, "decision_receipt_euid": None}


def report_decision_outcomes(decision):
    """Report the two owner results after Bloom commits its decision."""
    invocation = decision["rule_invocation"]["invocation_euid"]
    file = decision["evidence"]
    targets = {
        "bloom": {
            "service": "bloom",
            "object_kind": "lab-action",
            "euid": decision["decision_receipt_euid"],
            "target_euid_spec_version": decision["decision_receipt_euid_spec_version"],
            "tenant_id": decision["tenant_id"],
        },
        "dewey": {
            "service": "dewey",
            "object_kind": file["object_kind"],
            "euid": file["target_euid"],
            "target_euid_spec_version": file["target_euid_spec_version"],
            "tenant_id": file["target_tenant_id"],
            "revision": file["revision"],
        },
    }
    try:
        provider = Provider.configured()
    except ProviderUnavailable as exc:
        logger.warning("Pool outcome links pending for %s: %s", invocation, exc)
        return {owner: {"status": "pending", "reason": str(exc)} for owner in targets}
    url = (
        provider.ekman_origin
        + "/api/v1/rules/evaluations/"
        + quote(invocation, safe="")
        + "/outcomes"
    )
    reports = {}
    with httpx.Client(timeout=30.0, follow_redirects=False, trust_env=False) as client:
        for service, target in targets.items():
            try:
                response = client.post(
                    url,
                    headers={"Authorization": "Bearer " + provider.ekman_token},
                    json={
                        "idempotency_key": "pool-outcome/"
                        + digest([invocation, target]),
                        "outcome": target,
                    },
                )
                response.raise_for_status()
                receipt = response.json()
                reports[service] = {
                    "status": "linked",
                    "receipt_euid": receipt["receipt_euid"],
                    "tenant_id": receipt["tenant_id"],
                }
            except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
                reason = (
                    exc.response.status_code
                    if isinstance(exc, httpx.HTTPStatusError)
                    else type(exc).__name__
                )
                logger.warning(
                    "Pool outcome link pending for %s and %s (%s)",
                    invocation,
                    target["euid"],
                    reason,
                )
                reports[service] = {"status": "pending", "reason": str(reason)}
    return reports


def evaluate_proposal(proposal: dict) -> dict:
    """Both operator and Blueprint paths call this after reading Bloom's native proposal."""
    if proposal.get("decision_receipt_euid"):
        return {
            "status": "evaluated",
            "decision_receipt_euid": proposal["decision_receipt_euid"],
        }
    if proposal["policy_scope"] != LAB_POOL_RULE_SCOPE:
        return _await(
            "awaiting_approval",
            "Prepare the selected physical members under the lab-approved rule scope",
        )
    pin = proposal["rule_pin"]
    if (pin["rule_key"], pin["profile_revision"]) != (
        "daylily.pool-index-uniqueness",
        "daylily.sequencing-demux-identities/1",
    ):
        return _await(
            "awaiting_approval",
            "Select the whole-pool rule and its supported decoding profile",
        )
    if proposal.get("status") == "awaiting_approval":
        return _await(
            "awaiting_approval",
            "The draft has no active approval for this rule revision",
        )
    selected = proposal_approval(proposal, proposal["tenant_id"])
    if selected is None:
        return _await(
            "awaiting_approval",
            "The policy scope has no matching approval for this rule revision",
        )
    proof = selected["approval_evidence"]
    try:
        provider = Provider.configured(approval=proof)
        with httpx.Client(
            timeout=30.0, follow_redirects=False, trust_env=False
        ) as client:
            approval = provider.store.read_approval(client, proof)
            if not _approval(
                approval,
                proposal,
                exact_proposal_required="proposal_digest" in selected,
            ):
                return _await(
                    "awaiting_approval",
                    "The owning approval must authorize this scope and internal rule release",
                )
            decision_input = proposal["decision_input"]
            binding = {
                "decision_input": decision_input,
                "rule_pin": pin,
                "policy_scope": proposal["policy_scope"],
            }
            if decision_input.get("purpose") != "common_demultiplexing_scope":
                selection = proposal["selection"]
                binding["selection"] = {
                    **selection,
                    "source_well_euids": sorted(selection["source_well_euids"]),
                }
            canonical = digest(binding)
            if canonical != proposal["proposal_digest"]:
                return _await(
                    "awaiting_provider",
                    "The supplied native proposal and its digest differ",
                )
            # The physical source revisions stay in the signed owner input and native packet.
            # The validator's authored fields use typed, per-member revisions directly.
            rule_input = {
                key: value
                for key, value in decision_input.items()
                if key != "source_well_revisions"
            }
            identity = {
                "proposal_euid": proposal["proposal_euid"],
                "proposal_digest": canonical,
                "rule_pin": pin,
                "policy_scope": proposal["policy_scope"],
                "approval_evidence": proof,
                "project": approval["project"],
                "release_euid": approval["release_euid"],
            }
            evaluation_id = "pool-rule-evaluation/" + digest(identity)
            evaluation = client.post(
                provider.ekman_origin + "/api/v1/rules/evaluations",
                headers={"Authorization": "Bearer " + provider.ekman_token},
                json={
                    "project": approval["project"],
                    "release": pin["release"],
                    "key": pin["rule_key"],
                    "context": rule_input,
                    "idempotency_key": evaluation_id,
                    "expected_release_euid": approval["release_euid"],
                    "evidence": [
                        {
                            "service": "bloom",
                            "object_kind": "lab-action",
                            "euid": proposal["proposal_euid"],
                            "target_euid_spec_version": proposal[
                                "proposal_euid_spec_version"
                            ],
                            "tenant_id": proposal["tenant_id"],
                        }
                    ],
                },
            )
            if not evaluation.is_success:
                raise ProviderUnavailable(
                    f"Ekman rules returned HTTP {evaluation.status_code}"
                )
            try:
                reply = evaluation.json()
                invocation = EkmanPoolInvocation.model_validate(
                    {field: reply[field] for field in EkmanPoolInvocation.model_fields}
                )
                result = reply["result"]
                if result["outcome"] not in {
                    "PASS",
                    "FAIL",
                    "PENDING",
                } or not isinstance(result["findings"], list):
                    raise ValueError("Unknown pool decision shape")
            except (KeyError, TypeError, ValueError) as exc:
                raise ProviderUnavailable(
                    "Ekman returned an incomplete pool evaluation"
                ) from exc
            if (
                invocation.release_euid != approval["release_euid"]
                or invocation.release != pin["release"]
                or invocation.key != pin["rule_key"]
            ):
                return _await(
                    "awaiting_approval",
                    "This invocation does not belong to the approved internal rule release",
                )
            recorded = invocation.model_dump(mode="json")
            payload = {
                "schema": "daylily.pool-rule-evaluation/v2",
                "evaluation_id": evaluation_id,
                **identity,
                "rule_invocation": recorded,
                "decision_input": proposal["decision_input"],
                "result": result,
            }
            evidence = provider.store.publish(
                client, proposal["proposal_euid"], evaluation_id, payload
            )
            request = {
                "proposal_euid": proposal["proposal_euid"],
                "proposal_digest": canonical,
                "rule_pin": pin,
                "outcome": result["outcome"],
                "findings": result["findings"],
                "evaluation_id": evaluation_id,
                "evidence": evidence,
                "approval_evidence": proof,
                "rule_invocation": recorded,
            }
            response = client.post(
                provider.bloom_origin
                + "/api/v1/lab-actions/labware/pools/decision-results",
                headers={"Authorization": "Bearer " + provider.bloom_token},
                json=request,
            )
            if not response.is_success:
                raise ProviderUnavailable(
                    f"Bloom decision registration returned HTTP {response.status_code}"
                )
            decision = response.json()
            return {
                "status": "evaluated",
                "native_result": decision,
                "evaluation_id": evaluation_id,
                "rule_outcome_links": report_decision_outcomes(decision),
            }
    except ProviderUnavailable as exc:
        return _await("awaiting_provider", str(exc))
    except httpx.RequestError:
        return _await(
            "awaiting_provider",
            "The owner could not be reached. Resume this same proposal.",
        )
