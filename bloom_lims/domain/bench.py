"""Cross-Plan bench work over owned material, physical placement and signed operation receipts."""

from daylily_tapdb.external_references import ExternalReferenceService
from daylily_tapdb.factory import IdentityClaimOutcome, IdentityScope
from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.revisions import RevisionConflict, lock_records
from sqlalchemy import select

from bloom_lims.domain import bench_allocation as allocation
from bloom_lims.domain import bench_batches, bench_queues, workflow_evidence
from bloom_lims.domain import bench_disposition as disposition
from bloom_lims.domain import bench_fulfillment as fulfillment
from bloom_lims.domain import bench_inventory as inventory
from bloom_lims.domain import bench_sources as sources
from bloom_lims.domain.atlas_verification_reference import (
    ORDER_TEST_KIND,
    attach_verification,
    attest,
)
from bloom_lims.domain.labware import (
    WORKSET_MEMBERSHIP,
    LabwareService,
    identity,
    properties,
)

SOURCE = "bench_source_portion"
BIO = "bench_original_biospecimen"
INPUT_RECEIPT = "bench_input_receipt"
COMPLETION = "bench_finished_by_command"


class BenchService(
    bench_batches.BenchBatches,
    bench_queues.BenchQueues,
    fulfillment.VerifiedBench,
    sources.BenchSources,
    disposition.BenchDisposition,
    workflow_evidence.WorkflowEvidence,
    LabwareService,
):
    supported_operations = (
        LabwareService.supported_operations
        | bench_batches.METHODS
        | bench_queues.METHODS
        | fulfillment.DOMAIN_METHODS
        | sources.METHODS
        | disposition.METHODS
        | workflow_evidence.METHODS
        | {
            "attest_atlas_verification",
            "select_quant_input",
            "acknowledge_quant",
            "enqueue_bench",
            "claim_bench",
            "release_bench",
            "complete_bench",
        }
    )

    def attest_atlas_verification(self, request):
        return attest(self, request)

    def _item(self, euid):
        obj = self._require(euid)
        if identity(obj)["template_code"] != allocation.ITEM:
            raise ValueError("Select an actual Bloom bench item")
        return obj

    def _source(self, item):
        rows = self._lineages_from_parent(item, SOURCE)
        if len(rows) != 1:
            raise ValueError("Bench item has an unresolved source portion")
        return self._require(rows[0].child_instance.euid)

    def _qc(self, source):
        source = inventory.origin_portion(self, source)
        matches = [
            e.child_instance
            for e in self._lineages_from_parent(source, "measurement_of_material")
            if properties(e.child_instance).get("measurement", {}).get("assay")
            == "dna_quant"
        ]
        if len(matches) != 1:
            return ("unseen" if not matches else "ambiguous"), None
        qc = matches[0]
        return properties(qc)["measurement"]["outcome"], qc.euid

    def _row(self, item):
        p = properties(item)
        stage = p["stage"]
        exit_info = (
            disposition.exit_info(self, item) if stage == "biospecimen_exit" else None
        )
        if (
            exit_info
            and exit_info["receiving_referral"]
            and p["origin"] == "atlas_receiving"
            and not self._lineages_from_parent(item, SOURCE)
        ):
            # An empty physical tube can enter receiving without a specimen record.
            src = decision = alloc = None
            loc = self._holder_location(self._holder(exit_info["tube_euid"]), None)
            qc = "unseen"
        else:
            src = self._source(item)
            loc = self._location(src)
            qc, decision = self._qc(src)
            alloc = allocation.allocation_for(self, src)
        active = allocation.active_item(self, alloc)
        context = fulfillment.context_for(self, item)
        group = fulfillment.group_for(self, item)
        actual = (
            inventory.current_portion(self, src)
            if stage in {"quant", "library_prep", "gdna_storage"}
            else src
        )
        current_location = (
            self._location(actual) if actual and actual.uid != src.uid else loc
        )
        if stage == "gdna_storage":
            loc = current_location
        quant = (
            item
            if group and stage == "quant"
            else sources.member_for(self, group, src)
            if group and stage in {"library_prep", "gdna_storage"}
            else None
        )
        reason = {
            "unseen": "awaiting_quant_measurement",
            "ambiguous": "ambiguous_quant_measurements",
            "pass": "quant_measured_pass",
            "fail": "quant_measured_fail",
        }[qc]
        if stage == "extraction":
            reason = "source_registered"
        elif stage == "gdna_storage":
            reason = (
                "awaiting_amount_measurement"
                if p["state"] == "awaiting_measurement"
                else "gdna_inventory"
            )
        elif stage == "biospecimen_exit":
            reason = (
                "receiving_destruction_referral"
                if exit_info["receiving_referral"]
                else "source_transferred_to_extraction_rack_tube"
            )
        completion_edges = self._lineages_from_parent(item, COMPLETION)
        completed = (
            properties(completion_edges[0].child_instance) if completion_edges else {}
        )
        native = completed.get("result") or {}
        decision_evidence = []
        measurement = None
        if decision:
            qc_object = self._require(decision)
            measurement = properties(qc_object).get("measurement")
            decision_evidence = ExternalReferenceService(self.session).list_for_source(
                qc_object, relationship_type="decision_package"
            )["items"]
        return {
            "euid": item.euid,
            "euid_spec_version": identity(item)["euid_spec_version"],
            "work_key": p["work_key"],
            "origin": p["origin"],
            "stage": stage,
            "platform": p.get("platform"),
            "state": p["state"],
            "source_material_euid": src.euid if src else None,
            "source_location": loc,
            "source_receipt_euid": p.get("source_receipt_euid"),
            "biospecimen_euid": p.get("biospecimen_euid"),
            "atlas_test_euid": properties(context).get("atlas_test_euid")
            if context
            else p.get("atlas_test_euid"),
            "atlas_verification_euid": p.get("atlas_verification_euid"),
            "atlas_commercial_signed_review_euid": p.get(
                "atlas_commercial_signed_review_euid"
            ),
            "plan_id": p.get("plan_id"),
            "reason": p.get("reason"),
            "assigned_to": p.get("assigned_to"),
            "assigned_principal": p.get("assigned_principal"),
            "stage_reason": reason,
            "qc_state": qc,
            "qc_decision_euid": decision,
            "quant_input": self._input_selection(item) if stage == "quant" else None,
            "available_amount": inventory.measured(self, actual) if actual else None,
            "fulfillment": fulfillment.context_row(context) if context else None,
            "input_requirement_key": properties(group)["input_requirement_key"]
            if group
            else None,
            "selection_revision": properties(group)["selection_revision"]
            if group
            else None,
            "source_selection": sources.selection_info(self, group)
            if group and quant and stage == "quant"
            else None,
            "tube_exit": exit_info,
            "fulfillment_source_role": sources.source_state(self, group, quant)
            if quant
            else None,
            "fulfillment_source_material_euid": actual.euid if actual else None,
            "fulfillment_source_location": current_location,
            "disposition": p.get("disposition"),
            "destination": p.get("destination"),
            "atlas_test_tenant_id": p.get("atlas_test_tenant_id"),
            "atlas_review_tenant_id": p.get("atlas_review_tenant_id"),
            "signed_review_publication_euid": review.euid
            if (review := fulfillment.signed_review(self, item))
            else None,
            "method": properties(review)["command"]["request"].get("method")
            if review
            else None,
            "qc_measurement": measurement,
            "qc_rule_release": (measurement or {}).get("rule_release"),
            "qc_decision_evidence": decision_evidence,
            "input_source_material_euids": native.get("source_material_euids", []),
            "reservation": allocation.reservation_view(alloc, active),
            "queue_assignment": bench_queues.assignment_summary(self, item),
            "queue_managed": bool(p.get("queue_sequence")),
            "completion_receipt_euid": completion_edges[0].child_instance.euid
            if completion_edges
            else None,
            "completed_operation_key": completed.get("operation_id"),
            "output_operation_key": completed.get("operation_id"),
            "eluate_operation_key": p.get("eluate_operation_key"),
            "output_material_euid": (native.get("material") or {}).get("euid"),
            "output_holder_euid": (
                native.get("holder") or native.get("well") or {}
            ).get("euid"),
        }

    def item(self, euid):
        return self._row(self._item(euid))

    def by_key(self, key):
        row = self.session.scalar(
            select(generic_instance).where(
                *self._scope(generic_instance),
                generic_instance.identity_key == "bloom.bench.item/v1:" + key,
                generic_instance.is_deleted.is_(False),
            )
        )
        if row is None:
            raise LookupError(
                "No current Bloom bench item is registered for this exact work key"
            )
        return self._row(row)

    def items(
        self,
        *,
        stage=None,
        platform=None,
        state=None,
        origin=None,
        queue_euid=None,
        cursor=None,
        limit=50,
    ):
        template = self.template(allocation.ITEM)
        clauses = [
            *self._scope(generic_instance),
            generic_instance.template_uid == template.uid,
            generic_instance.is_deleted.is_(False),
            generic_instance.json_addl["properties"]["atlas_plate_disposition"]
            .as_string()
            .is_distinct_from("failed"),
        ]
        for field, value in (
            ("stage", stage),
            ("platform", platform),
            ("state", state),
            ("origin", origin),
        ):
            if value is not None:
                clauses.append(
                    generic_instance.json_addl["properties"][field].as_string() == value
                )
        if queue_euid:
            clauses.append(
                generic_instance.uid.in_(bench_queues.selected_for(self, queue_euid))
            )
        if cursor:
            clauses.append(generic_instance.euid > cursor)
        found = self.session.scalars(
            select(generic_instance)
            .where(*clauses)
            .order_by(generic_instance.euid)
            .limit(limit + 1)
        ).all()
        return {
            "items": [self._row(obj) for obj in found[:limit]],
            "next_cursor": found[limit - 1].euid if len(found) > limit else None,
        }

    def pick_sheet(self, request):
        euids = request["item_euids"]
        plate_euid = request["destination_plate_euid"]
        assignments = request["assignments"]
        if len(set(euids)) != len(euids):
            raise ValueError("A work item can appear only once on a pick sheet")
        items = [self._item(e) for e in euids]
        if any(
            properties(item).get("atlas_plate_disposition") == "failed"
            for item in items
        ):
            raise ValueError(
                "Work from a failed receiving plate is ineligible for picking"
            )
        rows = [self._row(item) for item in items]
        by_item = {r["euid"]: r for r in rows}
        groups = {}
        for r in rows:
            if (
                r["state"] == "completed"
                or r["reservation"]
                and r["reservation"]["item_euid"] != r["euid"]
            ):
                raise RevisionConflict(
                    "A selected item is completed or its source is reserved elsewhere"
                )
            at = r["source_location"]
            groups.setdefault(at["container_euid"] or at["holder_euid"], []).append(
                r["euid"]
            )
            r.update(destination=None, destination_well_euid=None)
        if plate_euid:
            plate = self._require(plate_euid)
            if properties(plate).get("atlas_plate_disposition") in {
                "pending",
                "failed",
            }:
                raise ValueError(
                    "Only accepted receiving plates can be selected for bench work"
                )
            if (plate.category, plate.type) != ("container", "plate"):
                raise ValueError("Select a destination plate")
            platforms = {r["platform"] for r in rows if r["platform"]}
            if len(platforms) > 1 or (
                properties(plate).get("platform")
                and platforms
                and properties(plate)["platform"] not in platforms
            ):
                raise ValueError(
                    "Use one compatible platform on each destination plate"
                )
            if len({r["stage"] for r in rows}) > 1:
                raise ValueError("A destination plate must serve one work stage")
        elif assignments:
            raise ValueError("Assignments require a destination plate")
        filled = set()
        assigned = set()
        for a in assignments:
            if a["item_euid"] not in by_item or a["item_euid"] in assigned:
                raise ValueError(
                    "A destination assignment must identify one selected item"
                )
            assigned.add(a["item_euid"])
            well = self.position_object(plate_euid, row=a["row"], column=a["column"])
            if well.euid in filled:
                raise ValueError("Two picks cannot occupy the same destination well")
            self._empty(well)
            filled.add(well.euid)
            row = by_item[a["item_euid"]]
            row.update(
                destination={
                    "plate_euid": plate_euid,
                    "well_euid": well.euid,
                    "position": properties(well)["position"],
                },
                destination_well_euid=well.euid,
            )
        return {
            "items": rows,
            "source_groups": [
                {"container_euid": e, "item_euids": ks} for e, ks in groups.items()
            ],
            "destination_plate_euid": plate_euid,
        }

    @staticmethod
    def _receipt_source(record):
        p = properties(record)
        if p.get("state") != "complete":
            raise ValueError("Source operation must be a completed native receipt")
        return p["command"]["method"], p["command"]["request"], p["result"]

    def _evidence_for_input(self, request, source):
        stage = request["stage"]
        origin = request["origin"]
        key = request.get("source_receipt_euid")
        if stage == "library_prep" and not request.get("platform"):
            raise ValueError("Choose the library preparation platform")
        if stage != "library_prep" and request.get("platform"):
            raise ValueError(
                "Extraction and quantification operate on the shared material"
            )
        verified_holder = request.get("verified_input_holder_euid")
        if verified_holder:
            location = self._location(source)
            if (
                stage != "quant"
                or origin != "plan"
                or key
                or not request.get("atlas_commercial_signed_review_euid")
                or request.get("biospecimen_euid") != source.euid
                or identity(source)["template_code"] != "material/sample/gdna/2.1"
                or properties(source).get("atlas_plate_disposition")
                in {"pending", "failed"}
                or location["holder_type"] not in {"tube", "well"}
                or location["holder_euid"] != verified_holder
            ):
                raise ValueError(
                    "Direct quant needs the signed commercial verification and the gDNA still in its identified holder"
                )
            return None
        if stage in ("quant", "library_prep") and not key and origin == "plan":
            raise ValueError(
                "The prior native source operation is required for this stage"
            )
        if not key:
            return None
        record = self._require(key)
        method, cmd, result = self._receipt_source(record)
        if stage == "quant":
            extracted = (
                method == "transfer"
                and cmd["kind"] == "extraction"
                and result["material"]["euid"] == source.euid
            )
            received = (
                method == "receive_plate"
                and properties(source).get("atlas_plate_disposition") == "accepted"
                and any(
                    (row.get("material") or {}).get("euid") == source.euid
                    for row in result["positions"]
                )
            )
            if not (extracted or received):
                raise ValueError(
                    "Quant requires the native extraction or accepted receiving receipt for this gDNA portion"
                )
        if stage == "library_prep" and not (
            method == "record_quant_decision"
            and cmd["gdna_material_euid"] == inventory.origin_portion(self, source).euid
            and cmd["measurement"]["outcome"] == "pass"
        ):
            raise ValueError(
                "The native passing quant decision must apply to this exact portion"
            )
        if stage == "library_prep" and origin == "plan":
            qc_result = self._require(result["result"]["euid"])
            evidence = ExternalReferenceService(self.session).list_for_source(
                qc_result, relationship_type="decision_package"
            )["items"]
            if not cmd.get("rule_release") or not any(
                e.get("target_service_id") == "dewey" for e in evidence
            ):
                raise ValueError(
                    "Plan library work requires a pinned rule release and its typed Dewey decision evidence"
                )
        return record

    def enqueue_bench(self, request, *, summary_only=False):
        source = self._require(request["source_material_euid"])
        self._location(source)
        refs = (
            "plan_id",
            "atlas_test_euid",
            "atlas_verification_euid",
            "biospecimen_euid",
        )
        if request["origin"] == "plan":
            if any(not request.get(k) for k in refs):
                raise ValueError(
                    "Plan work requires its Plan, accepted Test, verification and original BioSpecimen"
                )
        elif not (request.get("reason") or "").strip():
            raise ValueError("Give the purpose of the research work or deviation")
        if source.category != "material":
            raise ValueError("Only Bloom material portions are eligible for bench work")
        routing = sources.controlled_input(self, request, source)
        if routing is not None:
            context, group, initial_pick = routing
            if (
                properties(initial_pick)["stage"] == request["stage"]
                and self._source(initial_pick).uid == source.uid
            ):
                return {
                    "item": identity(initial_pick)
                    if summary_only
                    else self._row(initial_pick)
                }
        existing = self._evidence_for_input(request, source)
        if request["stage"] == "library_prep" and self._qc(source)[0] != "pass":
            raise ValueError("The exact material needs one passing gDNA quant decision")
        original = (
            self._require(request["biospecimen_euid"])
            if request.get("biospecimen_euid")
            else None
        )
        if original is not None and original.euid != source.euid:
            prov = self.material_provenance(source.euid)
            if original.euid not in {o["euid"] for o in prov["objects"]}:
                raise ValueError(
                    "The source material does not derive from the specified original BioSpecimen"
                )
        claim = self.factory.claim_instance_by_identity(
            self.session,
            template_code=allocation.ITEM,
            identity_key="bloom.bench.item/v1:" + request["work_key"],
            name=request["stage"] + " " + request["work_key"],
            scope=IdentityScope.TENANT,
            tenant_id=self.tenant_id,
            create_children=False,
            properties={**request, "state": "ready"},
            command_evidence={
                "contract": "bloom.bench.item/v1",
                "work_key": request["work_key"],
            },
        )
        item = claim.instance
        if claim.outcome == IdentityClaimOutcome.EXISTING:
            if any(properties(item).get(k) != v for k, v in request.items()):
                raise RevisionConflict(
                    "This work key already identifies a different bench obligation"
                )
            return {"item": identity(item) if summary_only else self._row(item)}
        self.created_objects.append(item)
        self._edge(item, source, SOURCE)
        if self.workset is not None:
            self._edge(self.workset, item, WORKSET_MEMBERSHIP)
        if original is not None:
            self._edge(item, original, BIO)
        if existing is not None:
            self._edge(item, existing, INPUT_RECEIPT)
        if request.get("verified_input_holder_euid"):
            self._edge(
                item,
                self._holder(request["verified_input_holder_euid"]),
                "verified_quant_input_holder",
            )
        if routing is not None:
            fulfillment.associate_group(self, context, group, item)
            authority = fulfillment.signed_review(self, initial_pick)
            self._edge(authority, item, fulfillment.CURRENT_REVIEW)
            accepted = properties(authority)["command"]["request"]
            fulfillment.atlas_ref(
                self,
                item,
                accepted["atlas_test_tenant_id"],
                accepted["atlas_test_euid"],
                ORDER_TEST_KIND,
                "bench_test",
            )
            fulfillment.ekman_plan_ref(
                self,
                item,
                request["plan_id"],
                fulfillment.adopted_workflow(self, context),
            )
            return {"item": identity(item) if summary_only else self._row(item)}
        for field, kind, relation in [
            ("atlas_test_euid", ORDER_TEST_KIND, "bench_test"),
            ("atlas_verification_euid", "verification", "bench_verification"),
        ]:
            if request.get(field):
                assertion = {
                    "source_euid": item.euid,
                    "service_id": "atlas",
                    "target_tenant_id": str(self.tenant_id),
                    "target_euid": request[field],
                    "object_kind": kind,
                    "relationship_type": relation,
                    "assertion_authority": "bloom.bench/v1",
                    "source_evidence": request["work_key"],
                }
                if field == "atlas_verification_euid":
                    attach_verification(
                        self,
                        assertion,
                        test_euid=request["atlas_test_euid"],
                        biospecimen_euid=request["biospecimen_euid"],
                        commercial_signed_review=request.get(
                            "atlas_commercial_signed_review_euid"
                        ),
                    )
                else:
                    self.attach_reference(assertion)
        if request.get("plan_id"):
            self.attach_identifier_reference(
                {
                    "source_euid": item.euid,
                    "namespace": "ekman",
                    "kind": "plan-instance",
                    "value": request["plan_id"],
                    "canonical_uri": None,
                    "relationship_type": "bench_plan",
                    "assertion_authority": "bloom.bench/v1",
                    "source_evidence": request["work_key"],
                }
            )
        return {"item": identity(item) if summary_only else self._row(item)}

    def claim_bench(self, request):
        item = self._item(request["item_euid"])
        source = self._source(item)
        loc = self._location(source)
        lock_records(self.session, [item, self._holder(loc["holder_euid"])])
        if properties(item)["state"] != "ready":
            raise RevisionConflict("Only a ready item can be claimed")
        stage = properties(item)["stage"]
        if stage in {"gdna_storage", "biospecimen_exit"}:
            raise ValueError(
                "Use the storage or physical exit operation for this queue item"
            )
        context, group = (
            fulfillment.context_for(self, item),
            fulfillment.group_for(self, item),
        )
        if (
            context
            and properties(item).get("origin") == "atlas_verification"
            and properties(context)["state"] != "adopted"
        ):
            raise RevisionConflict(
                "Explicitly start this bench stage and wait for the Test's Plan to adopt its picks"
            )
        if group and stage == "library_prep":
            lock_records(self.session, [group])
            sources.eligible_for_library(
                self, group, source, properties(item)["platform"]
            )
        if self._location_token(loc) != request["expected_location"]:
            raise RevisionConflict(
                "The source moved. Review its current location, then claim it"
            )
        bench_queues.check_claim(self, item, request)
        allocation.assign(self, source, item)
        allocation.update_state(
            self,
            item,
            state="claimed",
            assigned_to=self.email,
            assigned_principal=self.bench_actor_id,
            claimed_location=request["expected_location"],
        )
        return {"item": self._row(item)}

    def _held(
        self,
        item,
        *,
        allow_integration=False,
        require_original_location=True,
        expected_claim=None,
    ):
        src = self._source(item)
        current = self._location(src)
        lock_records(self.session, [item, self._holder(current["holder_euid"])])
        p = properties(item)
        if p["state"] != "claimed":
            raise RevisionConflict("Claim this portion first")
        if p.get("assigned_principal") != self.bench_actor_id and not (
            allow_integration and self.bench_plan_actor
        ):
            raise PermissionError(
                "The active bench claim belongs to a different operator"
            )
        if require_original_location and p.get(
            "claimed_location"
        ) != self._location_token(current):
            raise RevisionConflict(
                "Source location changed after claim. Release it, review the new position and claim it again"
            )
        alloc = allocation.allocation_for(self, src)
        edge = allocation.active_item(self, alloc)
        if edge is None or edge.child_instance_uid != item.uid:
            raise RevisionConflict("The source no longer has the item reservation")
        if expected_claim is not None and expected_claim != edge.euid:
            raise RevisionConflict("The claim changed. Review the current reservation.")
        return src, current, alloc

    def release_bench(self, request):
        item = self._item(request["item_euid"])
        _, _, a = self._held(
            item, require_original_location=False, expected_claim=request["claim_euid"]
        )
        allocation.free(self, a, item)
        allocation.update_state(
            self,
            item,
            state="ready",
            assigned_to=None,
            assigned_principal=None,
            claimed_location=None,
        )
        return {"item": self._row(item), "reason": request["reason"]}

    def transfer_target(self, euid, request):
        item = self._item(euid)
        source, loc, _ = self._held(item, expected_claim=request["claim_euid"])
        stage = properties(item)["stage"]
        group = fulfillment.group_for(self, item)
        if group and stage == "library_prep":
            lock_records(self.session, [group])
            sources.eligible_for_library(
                self, group, source, properties(item)["platform"]
            )
        if stage not in ("extraction", "library_prep"):
            raise ValueError("Record quant work through the pinned measurement service")
        dest = self._holder(request["destination_holder_euid"])
        if dest.type != "well":
            raise ValueError("Select a fixed output well on the destination plate")
        if stage == "extraction":
            eluate = (
                self._holder(request["eluate_holder_euid"])
                if request.get("eluate_holder_euid")
                else None
            )
            if (
                eluate is None
                or eluate.type != "tube"
                or not any(
                    e.parent_instance.type == "rack-slot"
                    for e in self._active_placements(eluate)
                )
            ):
                raise ValueError(
                    "Extraction needs an explicit movable eluate tube currently placed in a rack"
                )
            if request.get("reagent_well_euid"):
                raise ValueError("An index well is used during library preparation")
        else:
            if request.get("eluate_holder_euid"):
                raise ValueError("An eluate destination is only used during extraction")
            if self._qc(source)[0] != "pass":
                raise ValueError("Library preparation requires passing gDNA quant")
        return {
            "stage": stage,
            "platform": properties(item).get("platform"),
            "holder_euid": loc["holder_euid"],
            "item_euid": item.euid,
            "work_key": properties(item)["work_key"],
            "operational_use": properties(source).get("operational_use"),
        }

    def complete_bench(self, request):
        item = self._item(request["item_euid"])
        stage = properties(item)["stage"]
        source, _, a = self._held(
            item,
            allow_integration=True,
            expected_claim=request.get("physical_pick", {}).get("claim_euid"),
        )
        group = fulfillment.group_for(self, item)
        if group and stage == "library_prep":
            lock_records(self.session, [group])
            sources.eligible_for_library(
                self, group, source, properties(item)["platform"]
            )
        current = self.operation_receipt(request["bench_operation_key"])
        if current["state"] != "complete":
            raise ValueError("The named native operation has not completed")
        record = self._require(current["receipt"]["euid"])
        method, cmd, result = self._receipt_source(record)
        if stage == "quant":
            if (
                method != "record_quant_decision"
                or cmd["gdna_material_euid"] != source.euid
            ):
                raise ValueError(
                    "The recorded gate must evaluate this exact portion with a pinned quant file and decision"
                )
        else:
            expected = "extraction" if stage == "extraction" else "library"
            if method != "transfer" or cmd["kind"] != expected:
                raise ValueError(
                    "The native material transfer has the wrong work stage"
                )
            required_input = source.euid
            if request.get("eluate_operation_key"):
                if stage != "extraction":
                    raise ValueError("A preliminary eluate is only part of extraction")
                e = self.operation_receipt(request["eluate_operation_key"])
                m, ec, er = self._receipt_source(self._require(e["receipt"]["euid"]))
                if (
                    m != "transfer"
                    or ec["kind"] != "transfer"
                    or er["source_material_euids"] != [source.euid]
                ):
                    raise ValueError(
                        "The cited eluate does not come from the claimed source material"
                    )
                required_input = er["material"]["euid"]
                self._edge(
                    item, self._require(e["receipt"]["euid"]), "bench_eluate_command"
                )
            if result["source_material_euids"] != [required_input]:
                raise ValueError("The native transfer used a different source material")
            if (
                stage == "library_prep"
                and result["material"]["subtype"]
                != properties(item)["platform"].lower()
            ):
                raise ValueError("The native library belongs to another platform")
        allocation.free(self, a, item)
        self._edge(item, record, COMPLETION)
        allocation.update_state(
            self,
            item,
            state="completed",
            eluate_operation_key=request.get("eluate_operation_key"),
        )
        if stage == "library_prep":
            group = fulfillment.group_for(self, item)
            if group is not None:
                quant = sources.member_for(self, group, source)
                sources.refresh_storage(self, group, quant)
        return {
            "item": self._row(item),
            "bench_operation_key": request["bench_operation_key"],
        }

    def _input_edge(self, item):
        from bloom_lims.domain.labware import labware_edge

        edges = [
            e
            for e in self._lineages_from_parent(item, "bench_quant_input")
            if labware_edge(e).get("state") == "active"
        ]
        if len(edges) > 1:
            raise RevisionConflict("A single current quant input selection is required")
        return edges[0] if edges else None

    def _input_selection(self, item):
        link = self._input_edge(item)
        if link is None:
            return None
        receipt = link.child_instance
        cmd = properties(receipt)
        request = cmd["command"]["request"]
        fields = (
            "plate_euid",
            "tube_euid",
            "quant_file",
            "position_column",
            "value_column",
            "well_euid_column",
            "gdna_euid_column",
            "tube_euid_column",
            "unit",
        )
        selection = cmd.get("result") or {}
        return {
            **{k: request[k] for k in fields if k in request},
            "input_receipt_euid": receipt.euid,
            "input_operation_key": cmd["operation_id"],
            "position": selection.get("position"),
            "well_euid": selection.get("well_euid"),
            "gdna_material_euid": selection.get("gdna_material_euid"),
        }

    def select_quant_input(self, request):
        item = self._item(request["item_euid"])
        source, loc, _ = self._held(item)
        if properties(item)["stage"] != "quant":
            raise ValueError("Choose a claimed quant work item")
        if "tube_euid" in request:
            if (
                loc["holder_type"] != "tube"
                or loc["holder_euid"] != request["tube_euid"]
            ):
                raise ValueError("Select the tube that currently holds this gDNA")
        elif loc["holder_type"] != "well" or loc["plate_euid"] != request["plate_euid"]:
            raise ValueError("Select the fixed plate that currently holds this gDNA")
        doc = request["quant_file"]
        if doc["object_kind"] != "file":
            raise ValueError("Select a registered and versioned Dewey CSV file")
        old = self._input_edge(item)
        if (old.child_instance.euid if old is not None else None) != request.get(
            "supersedes_input_receipt_euid"
        ):
            raise RevisionConflict(
                "Review the existing selection before replacing it with another version"
            )
        edge = self._edge(item, self.receipt, "bench_quant_input")
        self._close_placement(old, edge)
        self._dewey_evidence(self.receipt, doc, "bench_quant_input_file")
        if loc["holder_type"] == "tube":
            self._edge(
                self.receipt,
                self._holder(loc["holder_euid"]),
                "bench_quant_source_tube",
            )
            if loc["rack_euid"]:
                self._edge(
                    self.receipt,
                    self._require(loc["rack_euid"]),
                    "bench_quant_source_rack",
                )
                self._edge(
                    self.receipt,
                    self._require(loc["slot_euid"]),
                    "bench_quant_source_slot",
                )
        else:
            self._edge(
                self.receipt,
                self._require(loc["plate_euid"]),
                "bench_quant_source_plate",
            )
            self._edge(
                self.receipt, self._require(loc["well_euid"]), "bench_quant_source_well"
            )
        self._edge(self.receipt, source, "bench_quant_source_portion")
        return {
            "item_euid": item.euid,
            "input_receipt_euid": self.receipt.euid,
            "gdna_material_euid": source.euid,
            **(
                {"tube_euid": loc["holder_euid"]}
                if loc["holder_type"] == "tube"
                else {}
            ),
            "plate_euid": loc["plate_euid"],
            "well_euid": loc["well_euid"],
            "position": loc["position"],
            "quant_file": doc,
        }

    def acknowledge_quant(self, request):
        item = self._item(request["item_euid"])
        source, loc, _ = self._held(item, allow_integration=True)
        if properties(item)["stage"] != "quant":
            raise ValueError("Choose a claimed quant item")
        selected = self._input_selection(item)
        if selected is None:
            raise ValueError("Select the registered Dewey CSV for this item first")
        _, result_euid = self._qc(source)
        if not result_euid:
            raise ValueError("The material has no unambiguous measured quant decision")
        qc = self._require(result_euid)
        matches = []
        for edge in self._lineages_to_child(qc, "operation_output"):
            record = edge.parent_instance
            method, cmd, result = self._receipt_source(record)
            if (
                method == "record_quant_decision"
                and cmd["quant_file"] == selected["quant_file"]
                and (
                    cmd.get("tube_euid")
                    == selected.get("tube_euid")
                    == loc["holder_euid"]
                    if loc["holder_type"] == "tube"
                    else cmd.get("plate_euid") == selected.get("plate_euid")
                    and cmd.get("well_euid") == loc["well_euid"]
                )
                and cmd["gdna_material_euid"] == source.euid
                and cmd["measurement"]["unit"] == selected["unit"]
                and result["result"]["euid"] == result_euid
            ):
                matches.append(record)
        if len(matches) != 1:
            raise ValueError(
                "No unique native quant decision matches the selected file revision, holder, portion and unit"
            )
        p = properties(matches[0])
        evidence = ExternalReferenceService(self.session).list_for_source(
            qc, relationship_type="decision_package"
        )["items"]
        if not p["command"]["request"].get("rule_release") or not any(
            e.get("target_service_id") == "dewey" for e in evidence
        ):
            raise ValueError(
                "The measured result still awaits its pinned rule and typed Dewey decision package"
            )
        return self.complete_bench(
            {"item_euid": item.euid, "bench_operation_key": p["operation_id"]}
        )
