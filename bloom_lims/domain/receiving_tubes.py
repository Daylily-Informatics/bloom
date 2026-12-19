"""Bloom-owned receiving holds and referrals for one physical tube at a time."""

from daylily_tapdb.revisions import RevisionConflict, lock_records

from bloom_lims.domain import bench_allocation as allocation
from bloom_lims.domain import bench_disposition as disposition
from bloom_lims.domain import bench_fulfillment as fulfillment
from bloom_lims.domain import bench_sources as sources
from bloom_lims.domain.labware import (
    DESTRUCTION_STATES,
    HOLD,
    LabwareService,
    identity,
    properties,
)


class ReceivingTubeService(LabwareService):
    supported_operations = {"receiving_tube_disposition"}

    def _tube(self, euid):
        tube = self._holder(euid)
        if tube.type != "tube":
            raise ValueError("Select a Bloom tube for receiving disposition")
        return tube

    def _destruction_state(self, tube):
        if (tube.bstatus or "").strip().lower() in DESTRUCTION_STATES:
            receipt = fulfillment.parent(self, tube, "recorded_tube_destruction")
            if receipt is None or properties(receipt).get("state") != "complete":
                raise RevisionConflict(
                    "Reconcile the physical disposition receipt for this tube"
                )
            return "destroyed", receipt
        if disposition.receiving_referral(self, tube) is None:
            return "none", None
        item = fulfillment.parent(self, tube, sources.EXIT_HOLDER)
        if item is None or properties(item)["state"] != "ready":
            raise RevisionConflict(
                "Reconcile the original tube exit item for this referral"
            )
        return disposition.referral_review(
            self, tube, self._source_preservation(tube)
        ), None

    def _state(self, tube):
        status, receipt = self._destruction_state(tube)
        return {
            "tube_euid": tube.euid,
            "tenant_id": str(self.tenant_id),
            "revision": tube.record_revision,
            "held": disposition.receiving_hold(self, tube) is not None,
            "destruction_status": status,
            "destruction_receipt_euid": receipt.euid if receipt else None,
            "destruction_receipt_euid_spec_version": (
                identity(receipt)["euid_spec_version"] if receipt else None
            ),
        }

    def receiving_disposition(self, euid):
        return self._state(self._tube(euid))

    def _refer(self, tube):
        if disposition.receiving_referral(self, tube) is not None:
            raise RevisionConflict(
                "This tube already has a receiving destruction referral"
            )
        item = fulfillment.parent(self, tube, sources.EXIT_HOLDER)
        if item is None:
            portion = fulfillment.single_edge(self._lineages_from_parent(tube, HOLD))
            item = sources.physical_item(
                self,
                "biospecimen_exit",
                portion.child_instance if portion else None,
                fulfillment.key("original-tube-exit/v1", tube.euid),
                origin="atlas_receiving",
                reason="Receiving destruction referral",
            )
            self._link_once(item, tube, sources.EXIT_HOLDER)
        else:
            lock_records(self.session, [item])
        if (properties(item)["stage"], properties(item)["state"]) != (
            "biospecimen_exit",
            "ready",
        ):
            raise RevisionConflict(
                "This tube has already exited the original tube queue"
            )
        self._edge(self.receipt, tube, disposition.RECEIVING_REFERRAL)
        self._edge(self.receipt, item, "referred_for_original_tube_exit")

    def receiving_tube_disposition(self, request):
        tube = self._tube(request["tube_euid"])
        lock_records(self.session, [tube])
        if tube.record_revision != request["expected_revision"]:
            raise RevisionConflict(
                "The tube changed. Review its current receiving disposition."
            )
        if (tube.bstatus or "").strip().lower() in DESTRUCTION_STATES:
            raise RevisionConflict(
                "This tube already has a physical disposal disposition"
            )
        action = request["action"]
        if action == "refer_destruction":
            self._refer(tube)
        elif action == "hold":
            if disposition.receiving_hold(self, tube) is not None:
                raise RevisionConflict(
                    "A receiving hold is already active for this tube"
                )
            self._edge(self.receipt, tube, disposition.RECEIVING_HOLD)
        elif action == "release_hold":
            held = disposition.receiving_hold(self, tube)
            if held is None:
                raise RevisionConflict(
                    "There is no active receiving hold for this tube"
                )
            release = self._edge(self.receipt, tube, "released_receiving_tube_hold")
            self._close_placement(held, release)
            self._edge(
                self.receipt, held.parent_instance, "released_receiving_hold_receipt"
            )
        else:
            raise ValueError("Unknown receiving tube disposition")
        # Native lineage determines the state. A real revision serializes changes
        # against the operator's reviewed tube, independent of its kit and siblings.
        allocation.update_state(
            self,
            tube,
            receiving_tube_disposition_revision=properties(tube).get(
                "receiving_tube_disposition_revision", 0
            )
            + 1,
        )
        return self._state(tube)
