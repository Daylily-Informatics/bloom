"""One-shot Atlas plate intake, with a native receipt and final disposition."""

from copy import deepcopy

from daylily_tapdb.factory import IdentityClaimOutcome, IdentityScope
from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records
from sqlalchemy.exc import IntegrityError

from bloom_lims.domain.bench import BenchService
from bloom_lims.domain.labware import (
    FIXED_MEMBERSHIP,
    HOLD,
    RECEIPT_TEMPLATE,
    identity,
    properties,
)

PLATE = "container/plate/fixed-plate-96/2.1"
GDNA = "material/sample/gdna/2.1"
CONTROL_PLATE = "receiving_plate"
DISPOSITION = "atlas_plate_disposition"


class ReceivingPlateService(BenchService):
    supported_operations = {
        "receive_plate",
        "dispose_receiving_plate",
        "handoff_receiving_quant",
    }
    manages_receiving_plates = True

    def execute(self, method, request, *, operation_key, operation, workset_euid=None):
        if workset_euid is not None:
            raise ValueError(
                "Bulk receiving plates are created independently of worksets"
            )
        original = (
            operation_key
            if method == "receive_plate"
            else request["receiving_operation_key"]
        )
        if not self.session.in_transaction():
            self.session.begin()
        claim = self.factory.claim_instance_by_identity(
            self.session,
            template_code=RECEIPT_TEMPLATE,
            identity_key="bloom.receiving-plate/v1:" + original,
            name="Atlas bulk plate admission",
            scope=IdentityScope.TENANT,
            tenant_id=self.tenant_id,
            properties={
                "receiving_operation_key": original,
                DISPOSITION: "unallocated",
            },
            command_evidence={"receiving_operation_key": original},
            create_children=False,
        )
        self.control = claim.instance
        lock_records(self.session, [self.control])
        state = properties(self.control)[DISPOSITION]
        if method == "handoff_receiving_quant" and state != "accepted":
            raise RevisionConflict(
                "Only an accepted receiving plate is eligible for gDNA quant"
            )
        if method == "receive_plate" and claim.outcome == IdentityClaimOutcome.EXISTING:
            raise RevisionConflict(
                "This plate admission has already been used. Read its receipt. A fresh import requires a new plate."
            )
        if (
            method == "dispose_receiving_plate"
            and request["disposition"] == "accepted"
            and state == "failed"
        ):
            raise RevisionConflict("Failed receiving plates cannot be accepted")
        return super().execute(
            method,
            request,
            operation_key=operation_key,
            operation=operation,
            workset_euid=None,
        )

    def _state(self, obj, state):
        data = deepcopy(obj.json_addl or {})
        data.setdefault("properties", {})[DISPOSITION] = state
        apply_guarded_fields(
            self.session,
            obj,
            {"json_addl": data},
            expected_revision=obj.record_revision,
        )

    def _plate_records(self, plate):
        wells = [
            edge.child_instance
            for edge in self._lineages_from_parent(plate, FIXED_MEMBERSHIP)
        ]
        materials = [
            edge.child_instance
            for well in wells
            for edge in self._lineages_from_parent(well, HOLD)
        ]
        return [plate, *wells, *materials]

    def receive_plate(self, request):
        plate = self._make(PLATE, request["name"])
        self._edge(self.control, plate, CONTROL_PLATE)
        positions = self._lineages_from_parent(plate, FIXED_MEMBERSHIP)
        wells = {
            (
                properties(edge.child_instance)["position"]["row"],
                properties(edge.child_instance)["position"]["column"],
            ): edge.child_instance
            for edge in positions
        }
        fills = {}
        created_count, edge_count = len(self.created_objects), len(self.created_edges)
        try:
            with self.session.begin_nested():
                for entry in request["wells"]:
                    address = entry["row"], entry["column"]
                    material = self._make(GDNA, entry["name"])
                    self._own(wells[address], material)
                    fills[address] = material
        except (ValueError, LookupError, RevisionConflict, IntegrityError) as exc:
            # The allocated plate and permanent wells survive. No partial set of
            # materials leaves the savepoint on a failed inventory operation.
            del self.created_objects[created_count:]
            del self.created_edges[edge_count:]
            for obj in [self.control, plate, *wells.values()]:
                self._state(obj, "failed")
            detail = (
                "Native material admission failed"
                if isinstance(exc, IntegrityError)
                else str(exc)
            )
            return {
                "plate": identity(plate),
                "positions": [],
                "disposition": "failed",
                "reason": detail,
            }
        for obj in [self.control, plate, *wells.values(), *fills.values()]:
            self._state(obj, "pending")
        result = []
        for edge in positions:
            well = edge.child_instance
            address = properties(well)["position"]
            material = fills.get((address["row"], address["column"]))
            result.append(
                {
                    "object": identity(well),
                    "position": address,
                    "membership_edge_euid": edge.euid,
                    "material": identity(material) if material is not None else None,
                }
            )
        return {"plate": identity(plate), "positions": result, "disposition": "pending"}

    def dispose_receiving_plate(self, request):
        state = request["disposition"]
        prior = properties(self.control)[DISPOSITION]
        links = self._lineages_from_parent(self.control, CONTROL_PLATE)
        if len(links) > 1:
            raise ValueError("A receiving admission has multiple physical plates")
        plate = links[0].child_instance if links else None
        if request.get("plate_euid") and (
            plate is None or plate.euid != request["plate_euid"]
        ):
            raise RevisionConflict(
                "The original receiving admission does not own that plate"
            )
        if state == "accepted" and (
            plate is None or prior not in {"pending", "accepted"}
        ):
            raise RevisionConflict(
                "Only a fully recorded pending plate can be accepted"
            )
        if (
            state == "failed"
            and prior == "accepted"
            and not request["atlas_commit_failed"]
        ):
            raise RevisionConflict(
                "An accepted plate can only fail when its original Atlas commit failed"
            )
        if prior != state:
            records = self._plate_records(plate) if plate is not None else []
            if state == "failed":
                handoffs = self._lineages_from_parent(
                    self.control, "receiving_quant_handoff"
                )
                for handoff in handoffs:
                    records.extend(
                        edge.child_instance
                        for edge in self._lineages_from_parent(
                            handoff.child_instance, "quant_work_item"
                        )
                    )
            if records:
                lock_records(self.session, records)
            for obj in [*records, self.control]:
                self._state(obj, state)
        self._edge(self.receipt, self.control, "receiving_disposition")
        return {
            "plate": identity(plate) if plate is not None else None,
            "disposition": state,
            "reason": request["reason"],
            "receiving_operation_key": request["receiving_operation_key"],
        }

    def handoff_receiving_quant(self, request):
        plate_links = self._lineages_from_parent(self.control, CONTROL_PLATE)
        if (
            len(plate_links) != 1
            or plate_links[0].child_instance.euid != request["plate_euid"]
        ):
            raise RevisionConflict(
                "The selected plate does not belong to this admission"
            )
        previous = self._lineages_from_parent(self.control, "receiving_quant_handoff")
        if previous:
            if len(previous) != 1:
                raise RevisionConflict("The plate has ambiguous quant handoff history")
            receipt = previous[0].child_instance
            saved = properties(receipt)["result"]
            return {
                "plate": saved["plate"],
                "quant_handoff_receipt_euid": receipt.euid,
                "quant_handoff_receipt_euid_spec_version": identity(receipt)[
                    "euid_spec_version"
                ],
                "quant_items": saved["quant_items"],
            }
        plate = plate_links[0].child_instance
        received = self.operation_receipt(request["receiving_operation_key"])
        rows = []
        for position in received["result"]["positions"]:
            material, well = position["material"], position["object"]
            if material is None:
                continue
            material_euid = material["euid"]
            work = self.enqueue_bench(
                {
                    "work_key": "received-gdna-quant:"
                    + self.control.euid
                    + ":"
                    + material_euid,
                    "stage": "quant",
                    "origin": "atlas_receiving",
                    "platform": None,
                    "source_material_euid": material_euid,
                    "source_receipt_euid": received["receipt"]["euid"],
                    "reason": "Verified incoming gDNA",
                    "biospecimen_euid": None,
                    "plan_id": None,
                    "atlas_test_euid": None,
                    "atlas_verification_euid": None,
                },
                summary_only=True,
            )
            item = self._require(work["item"]["euid"])
            self._edge(self.receipt, item, "quant_work_item")
            rows.append(
                {
                    "well_euid": well["euid"],
                    "material_euid": material_euid,
                    "item_euid": item.euid,
                }
            )
        self._edge(self.control, self.receipt, "receiving_quant_handoff")
        return {
            "plate": identity(plate),
            "quant_handoff_receipt_euid": self.receipt.euid,
            "quant_handoff_receipt_euid_spec_version": identity(self.receipt)[
                "euid_spec_version"
            ],
            "quant_items": rows,
        }
