"""Physical source exit and gDNA storage. Eligibility, placement and disposition are distinct facts."""

from datetime import datetime, timezone

from daylily_tapdb.external_references import (
    ExternalIdentifierTarget,
    ExternalReferenceService,
)
from daylily_tapdb.revisions import RevisionConflict, lock_records

from bloom_lims.domain import bench_allocation as alloc
from bloom_lims.domain import bench_fulfillment as f
from bloom_lims.domain import bench_inventory as inv
from bloom_lims.domain import bench_sources as sources
from bloom_lims.domain.labware import DESTRUCTION_STATES, identity, properties

RACK_DESIGNATION = "designated_gdna_storage_rack"
DESTRUCTION_DECISION = "operative_destruction_decision"
RECEIVING_HOLD = "receiving_tube_hold"
RECEIVING_REFERRAL = "receiving_destruction_referral"
METHODS = {
    "designate_storage_rack",
    "store_gdna",
    "retrieve_gdna",
    "exit_biospecimen",
    "record_destruction_decision",
}


def contexts_for_tube(service, tube):
    result = {}
    for edge in service._lineages_to_child(tube, f.ORIGINAL_HOLDER):
        pick = edge.parent_instance
        context = f.context_for(service, pick)
        if context is not None:
            review = f.signed_review(service, pick)
            pin = (
                properties(review)["command"]["request"].get("destruction_rule")
                if review
                else None
            )
            entry = result.setdefault(context.euid, {"context": context, "pins": set()})
            if pin:
                entry["pins"].add((pin["key"], pin["revision"]))
    return result


def live_decisions(service, tube):
    return f.active_edges(service, tube, DESTRUCTION_DECISION)


def receiving_hold(service, tube):
    return f.single_edge(f.incoming_active(service, tube, RECEIVING_HOLD))


def receiving_referral(service, tube):
    return f.parent(service, tube, RECEIVING_REFERRAL)


def exit_info(service, item):
    source = f.single_edge(service._lineages_from_parent(item, sources.EXIT_HOLDER))
    if not source:
        raise ValueError("The exit item has no original tube")
    tube = source.child_instance
    contexts = contexts_for_tube(service, tube)
    referral = receiving_referral(service, tube)
    preservation = service.tube_preservation(tube.euid)
    return {
        "tube_euid": tube.euid,
        "held": receiving_hold(service, tube) is not None,
        "receiving_referral": referral is not None,
        "referral_reason": properties(referral)["command"]["request"]["reason"]
        if referral
        else None,
        "referral_review": (
            referral_review(service, tube, preservation["active_restrictions"])
            if referral and properties(item)["state"] == "ready"
            else None
        ),
        "source_preservation": preservation,
        "tests": [
            {
                "intent_euid": uuid,
                "atlas_test_euid": properties(entry["context"])["atlas_test_euid"],
                "required_rules": [
                    {"key": key, "revision": rev} for key, rev in sorted(entry["pins"])
                ],
            }
            for uuid, entry in contexts.items()
        ],
        "decisions": [
            {
                "receipt_euid": e.child_instance.euid,
                **{
                    key: properties(e.child_instance)["command"]["request"].get(key)
                    for key in (
                        "scope",
                        "intent_euid",
                        "rule_key",
                        "rule_revision",
                        "outcome",
                        "expires_at",
                    )
                },
            }
            for e in live_decisions(service, tube)
        ],
    }


class DestructionReviewRequired(RevisionConflict):
    def __init__(self, message, *, status="requested"):
        super().__init__(message)
        self.status = status


def disposal_authorizations(service, tube):
    """Return the operative evidence without issuing a physical receipt."""
    contexts = contexts_for_tube(service, tube)
    exits = service._lineages_to_child(tube, sources.EXIT_HOLDER)
    if not contexts and not exits:
        return []
    now = datetime.now(timezone.utc)
    accepted = set()
    records = []
    pending = None
    epoch = properties(tube).get("ordered_disposition_revision", 0)
    for edge in live_decisions(service, tube):
        evidence = edge.child_instance
        cmd = properties(evidence)["command"]["request"]
        slot = cmd.get("intent_euid") or "general"
        expiry = cmd.get("expires_at")
        if properties(edge)["labware"].get("scope_revision") != epoch:
            pending = DestructionReviewRequired(
                "Disposition decision needs review against the current verified sources"
            )
            continue
        if expiry and datetime.fromisoformat(expiry.replace("Z", "+00:00")) <= now:
            pending = DestructionReviewRequired("Disposition decision has expired")
            continue
        if cmd["outcome"] != "allow":
            pending = DestructionReviewRequired(
                "Destruction is "
                + cmd["outcome"]
                + " under "
                + cmd["rule_key"]
                + " "
                + cmd["rule_revision"],
                status="denied" if cmd["outcome"] == "deny" else "requested",
            )
            if pending.status == "denied":
                raise pending
            continue
        accepted.add((slot, cmd["rule_key"], cmd["rule_revision"]))
        records.append(evidence)
    if pending is not None:
        raise pending
    if not any(scope == "general" for scope, _, _ in accepted):
        raise DestructionReviewRequired(
            "A current general destruction authorization has not been recorded"
        )
    for identifier, entry in contexts.items():
        if any((identifier, rule, rev) not in accepted for rule, rev in entry["pins"]):
            raise DestructionReviewRequired(
                "The Test-specific destruction rule has no current allowing decision"
            )
    return records


def referral_review(service, tube, restrictions):
    try:
        disposal_authorizations(service, tube)
    except DestructionReviewRequired as review:
        return review.status
    return "requested" if restrictions else "authorized"


def enforce_disposal(service, tube):
    if receiving_referral(service, tube) is not None:
        if properties(service.receipt)["command"]["method"] != "exit_biospecimen":
            raise RevisionConflict(
                "Scan the referred tube in the original tube exit queue"
            )
    for evidence in disposal_authorizations(service, tube):
        service._link_once(service.receipt, evidence, "destruction_authorized_by")


def close_original(service, tube, disposition, destination, reason):
    exits = service._lineages_to_child(tube, sources.EXIT_HOLDER)
    for edge in exits:
        item = edge.parent_instance
        if properties(item)["state"] == "ready":
            alloc.update_state(
                service,
                item,
                state="completed",
                disposition=disposition,
                destination=destination,
                reason=reason,
            )
            service._edge(item, service.receipt, "physical_tube_exit")
    # A placement can predate bench work or belong to a standalone tube.
    placements = service._active_placements(tube)
    if len(placements) > 1:
        raise RevisionConflict("Tube has multiple active placements")
    for placement in placements:
        holder = service._require(placement.parent_instance.euid)
        lock_records(service.session, [holder])
        service._close_placement(placement, service.receipt)
        service._record_holder_move(holder)
        service._record_holder_move(tube)


def rack(service, euid, *, storage):
    obj = service._require(euid)
    if obj.category != "container" or obj.type != "rack":
        raise ValueError("Scan the actual rack EUID")
    marked = bool(service._lineages_to_child(obj, RACK_DESIGNATION))
    if storage != marked:
        raise ValueError(
            "Select a designated gDNA storage rack"
            if storage
            else "Select a working rack for retrieval"
        )
    return obj


class BenchDisposition:
    def storage_tube_location(self, euid):
        tube = self._holder(euid)
        if tube.type != "tube":
            raise ValueError("Scan a movable tube")
        edge = f.single_edge(self._active_placements(tube))
        return {
            "tube_euid": tube.euid,
            "placement_euid": edge.euid if edge else None,
            "container_euid": edge.parent_instance.euid if edge else None,
        }

    def designate_storage_rack(self, request):
        obj = self._require(request["rack_euid"])
        if obj.category != "container" or obj.type != "rack":
            raise ValueError("Only a rack can be designated for gDNA storage")
        lock_records(self.session, [obj])
        if not self._lineages_to_child(obj, RACK_DESIGNATION):
            self._edge(self.receipt, obj, RACK_DESIGNATION)
            alloc.update_state(self, obj, bench_storage_designation="gdna")
        return {"rack_euid": obj.euid}

    def record_destruction_decision(self, request):
        tube = self._holder(request["tube_euid"])
        if tube.type != "tube":
            raise ValueError("Select the original BioSpecimen tube")
        lock_records(self.session, [tube])
        if (tube.bstatus or "").lower() in DESTRUCTION_STATES:
            raise ValueError("The tube already has a physical disposal")
        active = self._lineages_to_child(tube, sources.EXIT_HOLDER)
        if (
            len(active) != 1
            or properties(active[0].parent_instance)["state"] != "ready"
        ):
            raise ValueError("Select an original tube awaiting exit")
        context_id = request.get("intent_euid")
        if context_id and context_id not in contexts_for_tube(self, tube):
            raise ValueError(
                "This requested Test did not contribute an order link for the selected tube"
            )
        old = f.single_edge(
            [
                e
                for e in live_decisions(self, tube)
                if (
                    lambda c: (
                        c.get("intent_euid") == context_id
                        and c["rule_key"] == request["rule_key"]
                    )
                )(properties(e.child_instance)["command"]["request"])
            ]
        )
        if (old.child_instance.euid if old else None) != request[
            "expected_previous_euid"
        ]:
            raise RevisionConflict("Review the currently recorded disposition decision")
        self._dewey_evidence(
            self.receipt, request["evidence"], "tube_destruction_rule_evidence"
        )
        if context_id:
            self._edge(
                self.receipt, self._require(context_id), "disposition_for_ordered_test"
            )
        new = self._edge(
            tube,
            self.receipt,
            DESTRUCTION_DECISION,
            scope_revision=properties(tube).get("ordered_disposition_revision", 0),
        )
        self._close_placement(old, new)
        alloc.update_state(
            self,
            tube,
            bench_disposition_decision_revision=properties(tube).get(
                "bench_disposition_decision_revision", 0
            )
            + 1,
        )
        return {"tube_euid": tube.euid, "outcome": request["outcome"]}

    def exit_biospecimen(self, request):
        item = self._item(request["item_euid"])
        if properties(item)["stage"] != "biospecimen_exit":
            raise ValueError("Select an original BioSpecimen Tube exiting item")
        edge = f.single_edge(self._lineages_from_parent(item, sources.EXIT_HOLDER))
        if not edge:
            raise ValueError("Exit item lacks the actual source Tube")
        tube = self._require(edge.child_instance.euid)
        lock_records(self.session, [tube, item])
        if properties(item)["state"] != "ready":
            raise RevisionConflict("This original tube already exited")
        if request.get("scanned_tube_euid") is not None:
            if request["scanned_tube_euid"] != tube.euid:
                raise ValueError("The scanned tube is not the original source")
        else:
            target = ExternalIdentifierTarget(
                **request["scanned_identifier"],
                scope="tenant",
                tenant_id=self.tenant_id,
            )
            matches = ExternalReferenceService(self.session).find_sources(
                target, relationship_type="physical_identifier", limit=2
            )
            if {r["source"]["euid"] for r in matches["items"]} != {
                tube.euid
            } or matches["page"]["next_cursor"]:
                raise ValueError(
                    "The issuer-qualified label does not uniquely identify this original tube"
                )
        disposition = request["disposition"]
        if disposition != "destroyed" and receiving_referral(self, tube) is not None:
            raise RevisionConflict(
                "A receiving destruction referral requires destruction review"
            )
        if disposition == "destroyed":
            if (tube.bstatus or "").strip().lower() in DESTRUCTION_STATES:
                raise ValueError(
                    "This tube already has a physical disposal disposition"
                )
            # Share the status transition and the existing bench operation receipt.
            self.edit_properties(
                {
                    "euid": tube.euid,
                    "expected_revision": tube.record_revision,
                    "bstatus": disposition,
                    "correction_reason": request["reason"],
                }
            )
        else:
            close_original(
                self,
                tube,
                disposition,
                request["destination"].strip(),
                request["reason"],
            )
        return {"item": self._row(item), "disposition": disposition}

    def store_gdna(self, request):
        item = self._item(request["item_euid"])
        quant = f.parent(self, item, sources.STORAGE_WORK)
        if quant is None or properties(item)["stage"] != "gdna_storage":
            raise ValueError("Select a gDNA storage queue item")
        group = f.group_for(self, quant)
        original = self._source(quant)
        portion = inv.current_portion(self, original)
        tube = self._holder(request["tube_euid"])
        dest_rack = rack(self, request["rack_euid"], storage=True)
        lock_records(self.session, [group, quant, item, portion, tube])
        if properties(item)["state"] != "ready" or tube.type != "tube":
            raise RevisionConflict("Storage requires a ready item and a movable tube")
        if alloc.active_item(self, alloc.allocation_for(self, portion)):
            raise RevisionConflict("The portion has an active bench claim")
        for ref in self._lineages_to_child(original, "bench_source_portion"):
            candidate = ref.parent_instance
            if properties(candidate).get("stage") != "quant":
                continue
            other = f.group_for(self, candidate)
            if (
                other
                and sources.source_state(self, other, candidate) == "primary"
                and not sources.all_libraries_complete(self, other, candidate)
            ):
                raise RevisionConflict(
                    "A required library still needs this primary portion"
                )
        if sources.source_state(self, group, quant) not in {"primary", "reserve"}:
            raise RevisionConflict(
                "This quant portion is no longer selected for storage"
            )
        loc = self._location(portion)
        if self._location_token(loc) != request["expected_source_location"]:
            raise RevisionConflict("The source holder changed before storage")
        amount = inv.require_measured(self, portion, request["measurement_euid"])
        if amount["value"] <= 0:
            raise ValueError("Only a usable remainder can be stored")
        old = self._holder(loc["holder_euid"])
        if old.type == "well":
            moved = self.transfer(
                {
                    "kind": "transfer",
                    "source_holder_euids": [old.euid],
                    "destination_holder_euid": tube.euid,
                    "material_template_code": identity(portion)["template_code"],
                    "name": portion.name + " · storage",
                    "properties": {"transfer_qc_assay": "dna_quant"},
                }
            )
            stored = self._require(moved["material"]["euid"])
            inv.store_entire_amount(self, portion, stored, amount)
        elif old.type == "tube" and old.uid == tube.uid:
            stored = portion
        else:
            raise ValueError("Scan the actual movable tube holding this portion")
        slot = self.position_object(dest_rack.euid, **request["position"])
        if properties(slot).get("capacity") != 1:
            raise ValueError("gDNA storage requires a single-occupant rack position")
        placement = self.place(
            {
                "tube_euid": tube.euid,
                "rack_euid": dest_rack.euid,
                "position": request["position"],
                "expected_current_placement_euid": request[
                    "expected_tube_placement_euid"
                ],
            }
        )
        self._link_once(item, stored, sources.STORED_PORTION)
        self._edge(item, self.receipt, "stored_by_operator")
        alloc.update_state(self, item, state="stored")
        return {
            "item": self._row(item),
            "placement": placement,
            "stored_material_euid": stored.euid,
        }

    def retrieve_gdna(self, request):
        item = self._item(request["item_euid"])
        lock_records(self.session, [item])
        if (
            properties(item).get("stage") != "gdna_storage"
            or properties(item)["state"] != "stored"
        ):
            raise RevisionConflict("This portion is not in recorded gDNA storage")
        stored = f.single_edge(
            self._lineages_from_parent(item, sources.STORED_PORTION)
        ).child_instance
        loc = self._location(stored)
        source_rack = rack(self, request["rack_euid"], storage=True)
        source_slot = self.position_object(source_rack.euid, **request["position"])
        if (loc["holder_euid"], loc["slot_euid"], loc["position_lineage_euid"]) != (
            request["tube_euid"],
            source_slot.euid,
            request["expected_tube_placement_euid"],
        ):
            raise RevisionConflict(
                "The scanned tube and position do not match the recorded storage location"
            )
        dest = rack(self, request["destination_rack_euid"], storage=False)
        placement = self.place(
            {
                "tube_euid": loc["holder_euid"],
                "rack_euid": dest.euid,
                "position": request["destination_position"],
                "expected_current_placement_euid": loc["position_lineage_euid"],
            }
        )
        alloc.update_state(self, item, state="retrieved", reason=request["reason"])
        self._edge(item, self.receipt, "retrieved_by_operator")
        return {"item": self._row(item), "placement": placement}
