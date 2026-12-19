"""Bench selection belongs to a distinct product input, independent of platform."""

from daylily_tapdb.revisions import RevisionConflict, lock_records

from bloom_lims.domain import bench_allocation as allocation
from bloom_lims.domain import bench_fulfillment as f
from bloom_lims.domain import bench_inventory as inv
from bloom_lims.domain.labware import identity, properties

SOURCE_ROLE = "active_fulfillment_source"
REWORK = "requested_source_rework"
STORED_PORTION = "bench_stored_portion"
STORAGE_WORK = "quant_source_storage"
EXIT_TEST = "tube_exit_for_requested_test"
EXIT_HOLDER = "original_tube_exit"
METHODS = {
    "measure_portion",
    "choose_fulfillment_source",
    "record_rework",
    "promote_fulfillment_source",
}


def role_quant(service, edge):
    selected = f.single_edge(
        service._lineages_from_parent(edge.child_instance, "selected_quant_pick")
    )
    if selected is None:
        raise RevisionConflict("Source selection receipt has no quant pick")
    return selected.child_instance


def assign_role(service, group, quant, role):
    edge = service._edge(group, service.receipt, SOURCE_ROLE, role=role)
    service._edge(service.receipt, quant, "selected_quant_pick")
    return edge


def roles(service, group):
    result = {}
    for edge in f.active_edges(service, group, SOURCE_ROLE):
        quant = role_quant(service, edge)
        label = properties(edge)["labware"]["role"]
        if quant.euid in result or (
            label == "primary" and any(role == "primary" for _, role in result.values())
        ):
            raise RevisionConflict(
                "Required input has conflicting active source assignments"
            )
        result[quant.euid] = (edge, label)
    return result


def member_for(service, group, portion):
    root = inv.origin_portion(service, portion)
    for edge in service._lineages_to_child(root, "bench_source_portion"):
        item = edge.parent_instance
        if (
            properties(item)["stage"] == "quant"
            and (candidate_group := f.group_for(service, item))
            and candidate_group.uid == group.uid
        ):
            return item
    return None


def source_state(service, group, item):
    assignment = roles(service, group).get(item.euid)
    return assignment[1] if assignment else None


def controlled_input(service, request, source):
    """Resolve from an actual source-to-Test membership, independently of caller keys."""
    if request["origin"] != "plan":
        return None
    original_euid = request.get("biospecimen_euid")
    if not original_euid:
        return None
    original = service._require(original_euid)
    candidates = []
    for edge in service._lineages_to_child(original, "bench_original_biospecimen"):
        item = edge.parent_instance
        props = properties(item)
        if props.get("origin") != "atlas_verification" or props.get(
            "atlas_test_euid"
        ) != request.get("atlas_test_euid"):
            continue
        owner = request.get("atlas_test_tenant_id")
        if owner and props.get("atlas_test_tenant_id") != owner:
            continue
        if props["state"] in {"cancelled", "abandoned"}:
            raise RevisionConflict("The verified source pick was withdrawn")
        candidates.append(item)
    if not candidates:
        if request.get("input_requirement_key") or request.get("atlas_test_tenant_id"):
            raise ValueError(
                "No signed verification pick links this source to the requested Test"
            )
        return None
    if len(candidates) != 1:
        raise RevisionConflict(
            "Resolve the ambiguous source route before dispatching bench work"
        )
    item = candidates[0]
    group, context = f.group_for(service, item), f.context_for(service, item)
    lock_records(service.session, [context, group])
    if (
        request.get("input_requirement_key")
        and properties(group)["input_requirement_key"]
        != request["input_requirement_key"]
    ):
        raise ValueError(
            "Requested input role differs from its signed material handoff"
        )
    if (
        properties(context).get("plan_id") != request.get("plan_id")
        or properties(context)["state"] != "adopted"
    ):
        raise RevisionConflict(
            "Adopt the verified bench picks into this Test's Plan first"
        )
    if request["stage"] == "library_prep":
        eligible_for_library(service, group, source, request["platform"])
    return context, group, item


def eligible_for_library(service, group, portion, platform):
    if platform not in properties(group)["required_platforms"]:
        raise ValueError("This platform is not required by the signed product input")
    quant = member_for(service, group, portion)
    if quant is None or source_state(service, group, quant) != "primary":
        raise RevisionConflict(
            "The selected portion must be the active passing primary for this required input"
        )
    if inv.current_portion(service, service._source(quant)).uid != portion.uid:
        raise RevisionConflict(
            "Use the current physical portion after its full storage transfer"
        )
    for edge in service._lineages_from_parent(quant, STORAGE_WORK):
        if properties(edge.child_instance)["state"] == "stored":
            raise RevisionConflict(
                "Retrieve this source from its storage rack before picking library work"
            )


def physical_item(
    service, stage, source, work_key, *, reason, origin="bench_disposition"
):
    if source is None and (stage, origin) != ("biospecimen_exit", "atlas_receiving"):
        raise ValueError("Physical bench work requires a recorded source portion")
    item, new = f.claim(
        service,
        allocation.ITEM,
        "bloom.bench.item/v1:" + work_key,
        reason,
        {
            "origin": origin,
            "stage": stage,
            "work_key": work_key,
            "state": "ready",
            "reason": reason,
        },
    )
    if new and source is not None:
        service._edge(item, source, "bench_source_portion")
    return item


def record_tube_exit(service, extraction_item, source, tube, eluate):
    """Run within the native eluate transfer, before the extraction plate is complete."""
    if (
        not extraction_item
        or properties(extraction_item).get("stage") != "extraction"
        or tube.type != "tube"
    ):
        return
    item = physical_item(
        service,
        "biospecimen_exit",
        source,
        f.key("original-tube-exit/v1", tube.euid),
        reason="Original tube transferred to an extraction rack tube",
    )
    service._link_once(item, tube, EXIT_HOLDER)
    service._link_once(item, eluate, "transferred_to_extraction_rack_tube")
    service._link_once(service.receipt, item, "source_transfer_evidence")
    context = f.context_for(service, extraction_item)
    if context is not None:
        service._link_once(item, context, EXIT_TEST)


def all_libraries_complete(service, group, quant):
    root = service._source(quant)
    required = set(properties(group)["required_platforms"])
    completed = set()
    for edge in service._lineages_from_parent(group, f.GROUP_ITEMS):
        item = edge.child_instance
        p = properties(item)
        if p["stage"] == "library_prep" and p["state"] == "completed":
            if inv.origin_portion(service, service._source(item)).uid == root.uid:
                completed.add(p["platform"])
    return bool(required) and required <= completed


def refresh_storage(service, group, quant):
    role = source_state(service, group, quant)
    if role != "reserve" and not (
        role == "primary" and all_libraries_complete(service, group, quant)
    ):
        return
    original = service._source(quant)
    portion = inv.current_portion(service, original)
    amount = inv.measured(service, portion)
    storage = physical_item(
        service,
        "gdna_storage",
        original,
        f.key("gdna-storage/v1", group.euid, quant.euid),
        reason="Reserve gDNA"
        if role == "reserve"
        else "Remainder after required library preparation",
    )
    service._link_once(quant, storage, STORAGE_WORK)
    f.associate_group(service, f.context_for(service, quant), group, storage)
    if properties(storage)["state"] == "stored":
        return
    state = (
        "awaiting_measurement"
        if not amount or amount["state"] != "measured"
        else "ready"
        if amount["value"] > 0
        else "exhausted"
    )
    if properties(storage)["state"] != state:
        allocation.update_state(service, storage, state=state)


def selection_info(service, group):
    assignments = roles(service, group)
    selected = next(
        (
            role_quant(service, edge)
            for edge, role in assignments.values()
            if role == "primary"
        ),
        None,
    )
    primary = None
    if selected:
        original = service._source(selected)
        current = inv.current_portion(service, original)
        prior = [
            e.child_instance.euid
            for e in service._lineages_from_parent(selected, REWORK)
            if not service._lineages_to_child(e.child_instance, "promotion_used_rework")
        ]
        attempts = []
        for e in service._lineages_from_parent(group, f.GROUP_ITEMS):
            obj = e.child_instance
            p = properties(obj)
            if (
                p["stage"] == "library_prep"
                and p["state"] in {"claimed", "completed"}
                and inv.origin_portion(service, service._source(obj)).uid
                == original.uid
            ):
                attempts.append(
                    {"euid": obj.euid, "platform": p["platform"], "state": p["state"]}
                )
        primary = {
            "quant_item_euid": selected.euid,
            "portion_euid": current.euid,
            "available_amount": inv.measured(service, current),
            "rework_euids": prior,
            "library_attempts": attempts,
        }
    return {
        "primary": primary,
        "required_platforms": properties(group)["required_platforms"],
        "revision": properties(group)["selection_revision"],
        "requirement": properties(group)["input_requirement_key"],
    }


class BenchSources:
    def _reviewed_quant(self, request):
        item = self._item(request["item_euid"])
        group = f.group_for(self, item)
        if (
            group is None
            or properties(item)["stage"] != "quant"
            or properties(item)["state"] != "completed"
        ):
            raise ValueError("Select the completed ordered quant pick for this input")
        lock_records(self.session, [group, item])
        if (
            properties(group)["selection_revision"]
            != request["expected_selection_revision"]
        ):
            raise RevisionConflict(
                "Source selection changed. Review the current primary and reserves"
            )
        qc = self._qc(self._source(item))
        if qc[0] != "pass":
            raise ValueError(
                "Only a passing quant portion can advance or serve as reserve"
            )
        return group, item

    def measure_portion(self, request):
        portion = self._require(request["portion_euid"])
        if (
            identity(portion)["template_code"] != "material/sample/gdna/2.1"
            or inv.current_portion(self, portion).uid != portion.uid
        ):
            raise ValueError("Measure the current physical gDNA portion")
        lock_records(self.session, [portion])
        prior = inv.measured(self, portion)
        if (prior["receipt_euid"] if prior else None) != request[
            "expected_measurement_euid"
        ]:
            raise RevisionConflict("A newer amount has already been recorded")
        quantity = request["quantity"]
        inv.set_amount(
            self, portion, quantity["value"], quantity["unit"], request["method"]
        )
        root = inv.origin_portion(self, portion)
        for edge in self._lineages_to_child(root, "bench_source_portion"):
            quant = edge.parent_instance
            if (
                properties(quant).get("stage") == "quant"
                and (group := f.group_for(self, quant)) is not None
            ):
                refresh_storage(self, group, quant)
        return {
            "portion_euid": portion.euid,
            "available_amount": inv.measured(self, portion),
        }

    def choose_fulfillment_source(self, request):
        group, item = self._reviewed_quant(request)
        assignments = roles(self, group)
        current = assignments.get(item.euid)
        desired = request["role"]
        if current and current[1] == desired:
            return {"item": self._row(item)}
        if desired == "primary" and any(
            role == "primary" for _, role in assignments.values()
        ):
            raise RevisionConflict(
                "This required input already has a primary; promote a reserve through documented rework"
            )
        if current and desired == "reserve":
            raise RevisionConflict("Use documented rework to change the active primary")
        if current:
            change = self._edge(group, self.receipt, "source_selection_change")
            self._close_placement(current[0], change)
        assign_role(self, group, item, desired)
        allocation.update_state(
            self, group, selection_revision=properties(group)["selection_revision"] + 1
        )
        refresh_storage(self, group, item)
        return {"item": self._row(item)}

    def record_rework(self, request):
        group, primary = self._reviewed_quant(request)
        attempt = self._item(request["failed_work_item_euid"])
        other_group = f.group_for(self, attempt)
        if (
            source_state(self, group, primary) != "primary"
            or other_group is None
            or other_group.uid != group.uid
        ):
            raise ValueError(
                "Choose a failed work attempt for the active primary of this input"
            )
        if properties(attempt)["stage"] != "library_prep" or properties(attempt)[
            "state"
        ] not in {"claimed", "completed"}:
            raise ValueError(
                "A failed library attempt must have been claimed or completed"
            )
        if (
            inv.origin_portion(self, self._source(attempt)).uid
            != self._source(primary).uid
        ):
            raise ValueError("The failed attempt is for a different portion")
        self._dewey_evidence(
            self.receipt, request["evidence"], "source_rework_evidence"
        )
        self._edge(self.receipt, attempt, "failed_library_work")
        self._edge(primary, self.receipt, REWORK)
        return {"failed_attempt_euid": self.receipt.euid, "item": self._row(primary)}

    def promote_fulfillment_source(self, request):
        group, reserve = self._reviewed_quant(request)
        assignments = roles(self, group)
        primary_edges = [
            edge for edge, role in assignments.values() if role == "primary"
        ]
        if not primary_edges or source_state(self, group, reserve) != "reserve":
            raise RevisionConflict(
                "Promotion requires a current primary and an explicitly selected reserve"
            )
        primary_edge = primary_edges[0]
        primary = role_quant(self, primary_edge)
        failure = self._require(request["failed_attempt_euid"])
        if not any(
            e.child_instance_uid == failure.uid
            for e in self._lineages_from_parent(primary, REWORK)
        ):
            raise ValueError(
                "The failed-attempt receipt does not belong to the primary"
            )
        if self._lineages_to_child(failure, "promotion_used_rework"):
            raise RevisionConflict(
                "The failed-attempt receipt already authorized a promotion"
            )
        source = inv.current_portion(self, self._source(primary))
        lock_records(self.session, [source])
        amount = inv.require_measured(self, source, request["primary_measurement_euid"])
        needed = request["required"]
        if (
            needed["value"] <= 0
            or needed["unit"] != amount["unit"]
            or amount["value"] >= needed["value"]
        ):
            raise ValueError(
                "Promotion requires measured insufficiency in the required unit"
            )
        for edge in self._lineages_from_parent(group, f.GROUP_ITEMS):
            item = edge.child_instance
            if (
                properties(item)["stage"] != "library_prep"
                or inv.origin_portion(self, self._source(item)).uid
                != self._source(primary).uid
            ):
                continue
            state = properties(item)["state"]
            if state == "claimed":
                raise RevisionConflict(
                    "Release or complete the active primary pick before promotion"
                )
            if state == "ready":
                allocation.update_state(
                    self,
                    item,
                    state="cancelled",
                    reason="Primary replaced after documented rework",
                )
                self._edge(item, self.receipt, "superseded_on_promotion")
        for edge in self._lineages_from_parent(reserve, STORAGE_WORK):
            item = edge.child_instance
            if properties(item)["state"] in {
                "ready",
                "awaiting_measurement",
                "exhausted",
            }:
                allocation.update_state(
                    self, item, state="cancelled", reason="Reserve promoted"
                )
        change = self._edge(group, self.receipt, "source_selection_change")
        self._close_placement(primary_edge, change)
        self._close_placement(assignments[reserve.euid][0], change)
        assign_role(self, group, reserve, "primary")
        self._edge(self.receipt, failure, "promotion_used_rework")
        self._edge(
            self.receipt,
            self._require(amount["receipt_euid"]),
            "promotion_used_measurement",
        )
        allocation.update_state(
            self, group, selection_revision=properties(group)["selection_revision"] + 1
        )
        return {"item": self._row(reserve), "superseded_quant_item_euid": primary.euid}
