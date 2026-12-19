"""Bind verified Atlas identity without rewriting earlier external references."""

from daylily_tapdb.external_references import (
    ExternalReferenceService,
    TapDBObjectTarget,
)
from daylily_tapdb.services.object_operations import ObjectSelector, resolve_object

from bloom_lims.domain.labware import RECEIPT_TEMPLATE, identity, properties

OWNER_KIND = "pilot_verification"
ORDER_TEST_KIND = "order_test"
COMMERCIAL_REQUEST_KIND = "commercial_plan_request"
SIGNED_REVIEW_KIND = "reconciliation_receipt"
SIGNED_REVIEW_RELATION = "signed_atlas_verification_review"
ANNOTATION_KEY = "atlas.pilot-verification.owner-kind/v1"
FORMER_KINDS = {"verification", "accessioning_verification"}


def _target(service, euid, kind=OWNER_KIND):
    return TapDBObjectTarget(
        target_service_id="atlas",
        target_tenant_id=service.tenant_id,
        target_object_euid=euid,
        target_euid_spec_version=service.owner_spec(euid),
        target_object_kind=kind,
    )


def _recorded_attestation(service, reference, verification):
    # The runtime chooses the scope of a native annotation. The integration
    # receipt and its qualifying context are explicitly owned by the tenant.
    store = ExternalReferenceService(service.session)
    notes = set()
    cursor = None
    while True:
        page = store.find_sources(
            _target(service, verification),
            relationship_type="annotates_reference",
            assertion_authority="bloom",
            cursor=cursor,
        )
        for match in page["items"]:
            obj = match["source"]
            if (obj["category"], obj["type"], obj["subtype"], obj["version"]) == (
                "reference",
                "annotation",
                "generic",
                "1.0",
            ):
                notes.add(obj["euid"])
        cursor = page["page"]["next_cursor"]
        if cursor is None:
            break
    receipts = {}
    for euid in notes:
        note, _ = resolve_object(
            service.session, ObjectSelector(euid=euid, record_type="instance")
        )
        for evidence in service._lineages_to_child(
            note, "atlas_verification_owner_evidence"
        ):
            receipt = evidence.parent_instance
            values = properties(receipt)
            result = values.get("result", {})
            if (
                receipt.tenant_id != service.tenant_id
                or receipt.is_deleted
                or identity(receipt)["template_code"] != RECEIPT_TEMPLATE.strip("/")
                or values.get("state") != "complete"
                or values.get("command", {}).get("method")
                != "attest_atlas_verification"
                or result.get("external_reference_euid") != reference.euid
                or result.get("annotation_euid") != euid
                or result.get("verification") != verification
            ):
                continue
            receipts[receipt.euid] = receipt
    if len(receipts) > 1:
        raise ValueError("Atlas verification has conflicting source attestations")
    return next(iter(receipts.values()), None)


def _assert_target_scope(service, reference, verification):
    stored = properties(reference)
    if (
        stored.get("target_service_id"),
        stored.get("target_object_euid"),
        str(stored.get("target_tenant_id")),
    ) != ("atlas", verification, str(service.tenant_id)):
        raise ValueError(
            "The Atlas reference has a different issuer, identity or tenant"
        )
    return stored.get("target_object_kind")


def require_order_test_kind(service, test_euid):
    """Resolve a replay's Test before attaching any evidence to the receipt."""
    target = _target(service, test_euid, ORDER_TEST_KIND)
    existing = ExternalReferenceService(service.session).resolve(target)
    if existing is not None:
        kind = _assert_target_scope(service, existing, test_euid)
        if kind not in (None, ORDER_TEST_KIND):
            raise ValueError(
                f"Atlas Test object kind mismatch: expected {ORDER_TEST_KIND}, found {kind}. "
                "Resolve the existing reference with its owner before replay."
            )


def attach_verification(
    service, assertion, *, test_euid, biospecimen_euid, commercial_signed_review=None
):
    verification = assertion["target_euid"]
    if commercial_signed_review is not None:
        if commercial_signed_review == verification:
            raise ValueError(
                "The per-Test Plan request and the signed Verification review are distinct Atlas objects"
            )
        store = ExternalReferenceService(service.session)
        for euid, kind, relation in (
            (verification, COMMERCIAL_REQUEST_KIND, assertion["relationship_type"]),
            (commercial_signed_review, SIGNED_REVIEW_KIND, SIGNED_REVIEW_RELATION),
        ):
            prior = store.resolve(_target(service, euid, kind))
            if prior is not None and _assert_target_scope(service, prior, euid) not in {
                None,
                kind,
            }:
                raise ValueError(
                    "The Atlas target is already registered with a different owner type"
                )
            service.attach_reference(
                {
                    **assertion,
                    "target_euid": euid,
                    "object_kind": kind,
                    "relationship_type": relation,
                }
            )
        return
    reference = ExternalReferenceService(service.session).resolve(
        _target(service, verification)
    )
    kind = OWNER_KIND
    if reference is not None:
        stored_kind = _assert_target_scope(service, reference, verification)
        if stored_kind not in (None, OWNER_KIND):
            if stored_kind not in FORMER_KINDS:
                raise ValueError(
                    "The Atlas target is registered under a different object kind"
                )
            recorded = _recorded_attestation(service, reference, verification)
            data = properties(recorded)["result"] if recorded else {}
            expected = (
                OWNER_KIND,
                verification,
                test_euid,
                biospecimen_euid,
                str(service.tenant_id),
            )
            if (
                tuple(
                    data.get(k)
                    for k in (
                        "owner_kind",
                        "verification",
                        "test",
                        "biospecimen",
                        "tenant_id",
                    )
                )
                != expected
            ):
                raise ValueError(
                    "The earlier verification reference requires an Atlas owner attestation for this Test and BioSpecimen"
                )
            # TapDB owns immutable target metadata. The annotation carries the issuer's current type.
            kind = stored_kind
            service._link_once(
                service.receipt, recorded, "uses_atlas_verification_attestation"
            )
    return service.attach_reference({**assertion, "object_kind": kind})


def commercial_review_for_item(
    service, euid, *, test_euid, verification, biospecimen_euid
):
    from bloom_lims.domain import bench_fulfillment
    from bloom_lims.domain.bench_allocation import ITEM

    item = service._require(euid)
    if (
        identity(item)["template_code"] != ITEM
        or properties(item).get("origin") != "plan"
    ):
        raise ValueError("Select a native Plan bench item for the ordered Test")
    portions = service._lineages_from_parent(item, "bench_original_biospecimen")
    if len(portions) != 1 or portions[0].child_instance.euid != biospecimen_euid:
        raise ValueError("The accepted bench item has a different original BioSpecimen")
    store = ExternalReferenceService(service.session)

    def target(source, relation, kind):
        page = store.list_for_source(
            source,
            relationship_type=relation,
            assertion_authority="bloom.bench/v1",
            limit=2,
        )
        if len(page["items"]) != 1:
            raise ValueError(
                "The bench item lacks a distinct signed commercial Verification relationship"
            )
        ref = page["items"][0]
        if (ref.get("target_service_id"), str(ref.get("target_tenant_id"))) != (
            "atlas",
            str(service.tenant_id),
        ):
            raise ValueError(
                "The bench item's commercial reference has a different Atlas owner"
            )
        if ref.get("target_object_kind") != kind:
            raise ValueError(
                f"The {relation} reference requires Atlas object kind {kind}. "
                "Resolve the reference with the Atlas owner before using this bench item."
            )
        return ref["target_object_euid"]

    authority = item
    context = bench_fulfillment.context_for(service, item)
    if context is not None:
        # Adopted work links its Plan pick to the verified-pick publication that owns the Atlas references.
        authority = bench_fulfillment.signed_review(service, item)
        if authority is None:
            raise ValueError(
                "The Plan pick has no current signed Verification publication"
            )
        fulfillment = properties(context)
        review = properties(authority)
        command = review.get("command", {})
        signed = command.get("request", {})
        if (
            identity(context)["template_code"] != bench_fulfillment.FULFILLMENT
            or fulfillment.get("state") != "adopted"
            or fulfillment.get("plan_id") != properties(item)["plan_id"]
            or fulfillment.get("atlas_test_euid") != test_euid
            or review.get("state") != "complete"
            or command.get("method") != "verified_pick"
            or signed.get("atlas_test_euid") != test_euid
            or signed.get("source_material_euid") != biospecimen_euid
        ):
            raise ValueError(
                "The adopted fulfillment and signed source publication must belong to this Plan, Test and BioSpecimen"
            )
    if (
        target(item, "bench_test", ORDER_TEST_KIND) != test_euid
        or target(authority, "bench_verification", COMMERCIAL_REQUEST_KIND)
        != verification
    ):
        raise ValueError(
            "The bench item belongs to a different commercial Test or Plan request"
        )
    return item, target(authority, SIGNED_REVIEW_RELATION, SIGNED_REVIEW_KIND)


def attest(service, request):
    material = request["material"]
    if material["tenant_id"] != str(service.tenant_id):
        raise PermissionError(
            "The Atlas verified material is outside this Bloom tenant"
        )
    facts = {
        key: material[key]["euid"]
        for key in ("verification", "order", "test", "tube", "biospecimen")
    }
    context = service._require(request["context_euid"])
    context_type = identity(context)["template_code"].strip("/")
    context_data = properties(context)
    if (
        context_type == "data/bench-work/item/2.1"
        and context_data.get("origin") == "plan"
    ):
        prior = (
            context_data.get("atlas_verification_euid"),
            context_data.get("atlas_test_euid"),
            context_data.get("biospecimen_euid"),
        )
    elif (
        context_type == RECEIPT_TEMPLATE.strip("/")
        and context_data.get("state") == "complete"
        and context_data.get("command", {}).get("method")
        == "record_reference_replay_input"
    ):
        previous = context_data["result"]
        prior = (
            previous["atlas_verification_euid"],
            previous["atlas_test_euid"],
            previous["source_material_euid"],
        )
    else:
        raise ValueError(
            "Select an authenticated Plan work item or a completed historical research admission"
        )
    if prior != (facts["verification"], facts["test"], facts["biospecimen"]):
        raise ValueError(
            "The issuer export disagrees with the prior Test or physical source"
        )
    tube = service._holder(facts["tube"])
    material_record = service._require(facts["biospecimen"])
    if tube.type != "tube" or service._content(tube).uid != material_record.uid:
        raise ValueError(
            "Atlas and Bloom disagree on the registered source Tube and BioSpecimen"
        )
    store = ExternalReferenceService(service.session)
    ref = store.resolve(_target(service, facts["verification"]))
    if ref is None:
        raise ValueError("Owner attestation is for an existing external reference")
    original = _assert_target_scope(service, ref, facts["verification"])
    if original not in FORMER_KINDS:
        raise ValueError(
            "Only the two previously used Atlas verification labels need this attestation"
        )
    proof = request["owner_evidence"]
    if proof["object_kind"] != "file":
        raise ValueError(
            "The authoritative Atlas export must be a versioned Dewey file"
        )
    data = {
        **facts,
        "tenant_id": str(service.tenant_id),
        "owner_kind": OWNER_KIND,
        "prior_kind": original,
        "issuer_contract": material["contract"],
        "owner_evidence": proof,
    }
    recorded = _recorded_attestation(service, ref, facts["verification"])
    if recorded:
        existing = properties(recorded)["result"]
        if any(
            existing.get(key) != val
            for key, val in {
                **facts,
                "owner_evidence": proof,
                "owner_kind": OWNER_KIND,
            }.items()
        ):
            raise ValueError(
                "An existing owner attestation conflicts with this evidence"
            )
        # Another request with identical evidence can cite the first native receipt.
        service._link_once(
            service.receipt, recorded, "uses_atlas_verification_attestation"
        )
        return {
            key: existing[key]
            for key in (
                "external_reference_euid",
                "annotation_euid",
                "owner_kind",
                "retained_prior_kind",
                "owner_evidence",
                *facts,
            )
        }
    note = store.annotate(ref, authority="bloom", key=ANNOTATION_KEY, data=data)
    service._link_once(service.receipt, context, "qualified_prior_verification_context")
    service._link_once(service.receipt, note, "atlas_verification_owner_evidence")
    service._link_once(service.receipt, material_record, "verified_biospecimen")
    service._link_once(service.receipt, tube, "verified_receiving_tube")
    service._dewey_evidence(service.receipt, proof, "atlas_verification_native_export")
    for role, kind in (("order", "order"), ("test", ORDER_TEST_KIND)):
        service.attach_reference(
            {
                "source_euid": service.receipt.euid,
                "target_euid": facts[role],
                "service_id": "atlas",
                "target_tenant_id": str(service.tenant_id),
                "object_kind": kind,
                "relationship_type": "verified_" + role,
                "assertion_authority": "bloom.atlas-verification/v1",
                "source_evidence": proof["target_euid"] + "@" + proof["revision"],
            }
        )
    return {
        "external_reference_euid": ref.euid,
        "annotation_euid": note.euid,
        "owner_kind": OWNER_KIND,
        "retained_prior_kind": original,
        "owner_evidence": proof,
        **facts,
    }
