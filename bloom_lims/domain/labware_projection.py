"""Bloom-owned read-only labware, recorded relationships, and pool manifests."""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict

from daylily_tapdb.audit import query_audit_trail
from daylily_tapdb.external_references import (
    OPAQUE_IDENTIFIER_TEMPLATE_CODE,
    TAPDB_OBJECT_TEMPLATE_CODE,
    ExternalReferenceService,
)
from daylily_tapdb.history import HistoryService
from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.services.graph_payloads import build_object_detail_v2_payload
from daylily_tapdb.services.saved_queries import DefinitionModel, QueryExecutor
from pydantic import Field
from sqlalchemy import and_, or_, select, tuple_

from bloom_lims.domain.labware import (
    DERIVED,
    HOLD,
    OPERATION_OUTPUT,
    PLACEMENT,
    PLACEMENTS,
    VERSIONED_XRF_TEMPLATE,
    labware_edge,
    properties,
)
from bloom_lims.domain.labware_catalog import RECEIPT_TEMPLATE
from bloom_lims.domain.labware_contributions import project_contribution
from bloom_lims.domain.sequencing_indexes import (
    LABEL_FIELDS,
    SEQUENCE_FIELDS,
    effective_index,
    index_match,
)

CONTRACT = "bloom.labware/v2"
FIXED_MEMBERSHIP = "contains"
ORGANIZATIONAL = {"member_of", OPERATION_OUTPUT}
RECEIPT_COORDINATES = tuple(RECEIPT_TEMPLATE.split("/"))
EVIDENCE_SERVICES = ("ekman", "ekman-flow", "ursa", "dewey")
PHYSICAL_RELATIONS = (FIXED_MEMBERSHIP, HOLD, PLACEMENT)


def diagnostic(code, message, euid=None):
    issue = {"code": code, "message": message, "service_id": "bloom"}
    if euid is not None:
        issue["euid"] = euid
    return issue


class PhysicalCoverage:
    """Track complete outgoing membership/occupancy reads during traversal."""

    def __init__(self):
        self.scanned = set()
        self.required = defaultdict(set)

    def record(self, parents, adjacent):
        self.scanned.update(parents)
        for edge in adjacent:
            if edge.parent_instance_uid in parents and edge.relationship_type in {
                FIXED_MEMBERSHIP,
                HOLD,
                PLACEMENT,
            }:
                self.required[edge.parent_instance_uid].add(edge.uid)

    def complete(self, nodes, included):
        # A depth boundary can still prove an empty well. Conversely a returned
        # position with an omitted endpoint never establishes absence.
        visible = {edge.uid for edge in included}
        return {
            obj.euid
            for obj in nodes
            if obj.uid in self.scanned and self.required[obj.uid] <= visible
        }


def iso(value):
    return value.isoformat() if value is not None else None


def placement_end(session, edge):
    """Read the actual closing revision, never a node/edge modification date."""
    if labware_edge(edge).get("state") == "active":
        return None
    cursor = None
    while True:
        entries = query_audit_trail(
            session,
            euid=edge.euid,
            record_table="generic_instance_lineage",
            order="asc",
            cursor=cursor,
        )
        for entry in entries:
            before = (
                (entry.before_state or {})
                .get("json_addl", {})
                .get("properties", {})
                .get("labware", {})
            )
            after = (
                (entry.after_state or {})
                .get("json_addl", {})
                .get("properties", {})
                .get("labware", {})
            )
            if before.get("state") == "active" and after.get("state") == "superseded":
                return {
                    "at": entry.changed_at,
                    "operation_id": after.get("closed_by_operation_id"),
                    "operation_receipt_euid": after.get(
                        "closed_by_operation_receipt_euid"
                    ),
                    "history": {
                        "audit_uid": entry.audit_uid,
                        "changed_at": iso(entry.changed_at),
                        "record_revision": (entry.after_state or {}).get(
                            "record_revision"
                        ),
                    },
                }
        if len(entries) < 500:
            raise ValueError(
                f"{edge.euid}: complete native placement-closing revision unavailable"
            )
        last = entries[-1]
        cursor = (last.changed_at, last.audit_uid)


class LabwareProjection:
    def __init__(self, service):
        self.service = service
        self.session = service.session

    def _scope(self, model):
        return (
            model.tenant_id == self.service.tenant_id,
            model.issuer_app_code == self.service.owner_repo_name,
            model.domain_code == self.service.domain_code,
        )

    def _inventory_scope(self):
        # Bench contexts, worksets, operation commands and subject records can
        # expose commercial relationships. Inventory read is no grant to them.
        obj = generic_instance
        return and_(
            obj.tenant_id == self.service.tenant_id,
            or_(
                obj.category.in_(("container", "material", "equipment")),
                and_(
                    obj.category == "data",
                    obj.type.in_(("qc", "sequencing-run", "seq-data-xfer")),
                ),
            ),
        )

    def _evidence_scope(self):
        obj = generic_instance
        target = obj.json_addl["properties"]
        return and_(
            or_(obj.tenant_id.is_(None), obj.tenant_id == self.service.tenant_id),
            tuple_(obj.category, obj.type, obj.subtype, obj.version).in_(
                [
                    tuple(code.strip("/").split("/"))
                    for code in (TAPDB_OBJECT_TEMPLATE_CODE, VERSIONED_XRF_TEMPLATE)
                ]
            ),
            target["target_tenant_id"].as_string() == str(self.service.tenant_id),
            target["target_service_id"].as_string().in_(EVIDENCE_SERVICES),
        )

    def _next_rows(self, frontier, *, incoming, as_of, relation=None, focus=None):
        """Apply direction, owner visibility and recorded time before the budget."""
        edge, obj = generic_instance_lineage, generic_instance
        source, destination = edge.parent_instance_uid, edge.child_instance_uid
        endpoint_scope = self._inventory_scope()
        if incoming:
            source, destination = destination, source
        elif relation is None:
            endpoint_scope = or_(endpoint_scope, self._evidence_scope())
        endpoint = and_(
            obj.uid == destination,
            obj.domain_code == self.service.domain_code,
            obj.issuer_app_code == self.service.owner_repo_name,
            obj.is_deleted.is_(False),
            endpoint_scope,
        )
        if as_of is not None:
            endpoint = and_(endpoint, obj.created_dt <= as_of)
        # Preserve evidence that a physical endpoint is unavailable without
        # publishing that endpoint or counting it against the visible budget.
        query = (
            select(edge, obj)
            .outerjoin(obj, endpoint)
            .where(
                *self._scope(edge),
                edge.is_deleted.is_(False),
                source.in_(frontier),
                # Output evidence is opt-in only for the selected native receipt.
                edge.relationship_type == OPERATION_OUTPUT
                if relation == OPERATION_OUTPUT
                else edge.relationship_type.not_in(ORGANIZATIONAL),
                or_(
                    obj.uid.is_not(None),
                    edge.relationship_type.in_(PHYSICAL_RELATIONS),
                ),
            )
        )
        if as_of is not None:
            query = query.where(edge.created_dt <= as_of)
        if relation is not None and relation != OPERATION_OUTPUT:
            query = query.where(edge.relationship_type == relation)
        if focus is not None:
            query = query.order_by((obj.euid == focus).desc().nulls_last())
        return self.session.execute(query.order_by(obj.euid, edge.euid))

    def _directional_neighborhood(
        self, start_euid, *, parent_depth, depth, max_nodes, focus_euid, as_of
    ):
        obj = generic_instance
        query = select(obj).where(
            obj.euid == start_euid,
            *self._scope(obj),
            obj.is_deleted.is_(False),
            or_(
                self._inventory_scope(),
                and_(
                    obj.category == RECEIPT_COORDINATES[0],
                    obj.type == RECEIPT_COORDINATES[1],
                    obj.subtype == RECEIPT_COORDINATES[2],
                    obj.version == RECEIPT_COORDINATES[3],
                ),
            ),
        )
        if as_of is not None:
            query = query.where(obj.created_dt <= as_of)
        root = self.session.scalar(query)
        if root is None:
            raise LookupError("Labware root unavailable")

        nodes, edges = {root.uid: root}, {}
        coverage = PhysicalCoverage()
        truncated = False

        def take(frontier, *, incoming=False, relation=None, focus=None):
            nonlocal truncated
            if not frontier:
                return set()
            reached = set()
            rows = self._next_rows(
                frontier, incoming=incoming, relation=relation, focus=focus, as_of=as_of
            )
            if not incoming:
                coverage.scanned.update(frontier)
            for edge, target in rows:
                if not incoming and edge.relationship_type in PHYSICAL_RELATIONS:
                    coverage.required[edge.parent_instance_uid].add(edge.uid)
                if target is None:
                    continue
                if target.uid not in nodes and len(nodes) >= max_nodes:
                    truncated = True
                    continue
                nodes[target.uid] = target
                edges[edge.uid] = edge
                if target.category != "reference":
                    reached.add(target.uid)
            return reached

        # Preserve the owner-issued map at 0/0. It is context, never a
        # traversal frontier. The selected position wins a tight node budget.
        focus = root
        if root.type in {"plate", "rack"}:
            keys = take({root.uid}, relation=FIXED_MEMBERSHIP, focus=focus_euid)
            position_type = "well" if root.type == "plate" else "rack-slot"
            positions = {uid for uid in keys if nodes[uid].type == position_type}
            if focus_euid is not None and focus_euid != start_euid:
                if max_nodes < 2:
                    raise ValueError(
                        "The node budget cannot preserve the selected position"
                    )
                focus = next(
                    (nodes[uid] for uid in positions if nodes[uid].euid == focus_euid),
                    None,
                )
                if focus is None:
                    raise LookupError("Selected position unavailable in this labware")
            contents = HOLD if root.type == "plate" else PLACEMENT
            take(positions, relation=contents)
        elif focus_euid is not None and focus_euid != start_euid:
            raise LookupError("Selected position unavailable in this labware")

        # Separate visited sets prevent a turn through a parent into its peers,
        # even when the same record appears in both directions or in the map.
        receipt = (
            root.category,
            root.type,
            root.subtype,
            root.version,
        ) == RECEIPT_COORDINATES
        for incoming, distance in ((True, parent_depth), (False, depth)):
            # The command body and incoming context can identify other requests.
            # Only its own authorized native output edges enter this view.
            if receipt and incoming:
                continue
            seen = frontier = {focus.uid}
            for level in range(distance):
                relation = OPERATION_OUTPUT if receipt and level == 0 else None
                reached = take(frontier, incoming=incoming, relation=relation)
                frontier = reached - seen
                if not frontier:
                    break
                seen.update(frontier)

        objects, included = list(nodes.values()), list(edges.values())
        return root, objects, included, truncated, coverage.complete(objects, included)

    def neighborhood(self, root_euid, depth=12, max_nodes=2000):
        root = self.service._require(root_euid)
        nodes, edges, frontier = {root.uid: root}, {}, {root.uid}
        coverage = PhysicalCoverage()
        truncated = False
        for level in range(depth + 1):
            adjacent = list(
                self.session.scalars(
                    select(generic_instance_lineage).where(
                        *self._scope(generic_instance_lineage),
                        generic_instance_lineage.is_deleted.is_(False),
                        generic_instance_lineage.relationship_type
                        != "operation_output",
                        or_(
                            generic_instance_lineage.parent_instance_uid.in_(frontier),
                            generic_instance_lineage.child_instance_uid.in_(frontier),
                        ),
                    )
                )
            )
            coverage.record(frontier, adjacent)
            if root.type != "workset":
                adjacent = [
                    edge for edge in adjacent if edge.relationship_type != "member_of"
                ]
            missing = {
                uid
                for edge in adjacent
                for uid in (edge.parent_instance_uid, edge.child_instance_uid)
            } - nodes.keys()
            if level == depth or len(nodes) + len(missing) > max_nodes:
                truncated = bool(missing)
                edges.update(
                    {
                        edge.uid: edge
                        for edge in adjacent
                        if edge.parent_instance_uid in nodes
                        and edge.child_instance_uid in nodes
                    }
                )
                break
            edges.update({edge.uid: edge for edge in adjacent})
            if not missing:
                break
            reference_coordinates = [
                tuple(code.strip("/").split("/"))
                for code in (
                    TAPDB_OBJECT_TEMPLATE_CODE,
                    VERSIONED_XRF_TEMPLATE,
                    OPAQUE_IDENTIFIER_TEMPLATE_CODE,
                )
            ]
            found = list(
                self.session.scalars(
                    select(generic_instance).where(
                        generic_instance.domain_code == self.service.domain_code,
                        generic_instance.issuer_app_code
                        == self.service.owner_repo_name,
                        or_(
                            generic_instance.tenant_id == self.service.tenant_id,
                            and_(
                                generic_instance.tenant_id.is_(None),
                                tuple_(
                                    generic_instance.category,
                                    generic_instance.type,
                                    generic_instance.subtype,
                                    generic_instance.version,
                                ).in_(reference_coordinates),
                            ),
                        ),
                        generic_instance.uid.in_(missing),
                        generic_instance.is_deleted.is_(False),
                    )
                )
            )
            nodes.update({node.uid: node for node in found})
            # Native external references are explicit terminal boundaries here.
            frontier = {node.uid for node in found if node.category != "reference"}
            if not frontier:
                break
        included = [
            edge
            for edge in edges.values()
            if edge.parent_instance_uid in nodes and edge.child_instance_uid in nodes
        ]
        objects = list(nodes.values())
        return root, objects, included, truncated, coverage.complete(objects, included)

    def graph(
        self,
        start_euid,
        depth=12,
        max_nodes=2000,
        *,
        parent_depth=None,
        focus_euid=None,
        request_euid=None,
        tube_euid=None,
        biospecimen_euid=None,
        material_focus_euid=None,
        as_of=None,
    ):
        if request_euid is not None:
            raise PermissionError("Per-viewer request authorization is unavailable")
        directional = parent_depth is not None
        if not directional and (focus_euid is not None or as_of is not None):
            raise ValueError("Focus and replay require both directional depths")
        scoped = any(
            key is not None
            for key in (tube_euid, biospecimen_euid, material_focus_euid)
        )
        if scoped and not (
            directional and focus_euid and tube_euid and biospecimen_euid
        ):
            raise ValueError(
                "A contribution needs a selected well and both material keys"
            )
        history_boundary = HistoryService(self.session).capture_boundary()
        boundary = False
        if scoped:
            result, boundary = project_contribution(
                self.service,
                start_euid=start_euid,
                focus_euid=focus_euid,
                tube_euid=tube_euid,
                biospecimen_euid=biospecimen_euid,
                material_focus_euid=material_focus_euid,
                parent_depth=parent_depth,
                depth=depth,
                max_nodes=max_nodes,
                as_of=as_of,
            )
        elif directional:
            result = self._directional_neighborhood(
                start_euid,
                parent_depth=parent_depth,
                depth=depth,
                max_nodes=max_nodes,
                focus_euid=focus_euid,
                as_of=as_of,
            )
        else:
            result = self.neighborhood(start_euid, depth, max_nodes)
        root, objects, lineages, truncated, complete = result
        by_uid = {obj.uid: obj for obj in objects}
        diagnostics, nodes, edges, events = [], {}, [], []
        if boundary:
            diagnostics.append(
                diagnostic(
                    "contribution_boundary",
                    "Shared or unresolved material limits the proved contribution.",
                )
            )
        action_root = (
            directional
            and (root.category, root.type, root.subtype, root.version)
            == RECEIPT_COORDINATES
        )
        if action_root and parent_depth:
            diagnostics.append(
                diagnostic(
                    "action_context_unavailable",
                    "An action receipt exposes only its physical outputs in this view.",
                    root.euid,
                )
            )
        external_references, outbound = [], defaultdict(list)
        if directional:
            for edge in lineages:
                if by_uid[edge.child_instance_uid].category == "reference":
                    outbound[edge.parent_instance_uid].append(edge)
        if truncated:
            diagnostics.append(
                diagnostic("bounded", "The requested limits omit some relationships.")
            )
        for obj in objects:
            props = properties(obj)
            node = build_object_detail_v2_payload(
                obj,
                record_type="instance",
                service_id="bloom",
                outbound_lineages=outbound[obj.uid] if directional else None,
            )
            if directional:
                # TapDB verifies the assertion and typed target. Never derive
                # a crossing from a copied identifier or send arbitrary source
                # properties, labels of foreign objects or assertion payloads.
                selected = {item.euid: item for item in outbound[obj.uid]}
                for ref in node["external_refs"]:
                    assertion = selected[ref["lineage_euid"]]
                    external_references.append(
                        {
                            "source_euid": obj.euid,
                            "target_service_id": ref["target_service_id"],
                            "target_tenant_id": ref["target_tenant_id"],
                            "target_euid": ref["target_object_euid"],
                            "target_euid_spec_version": ref["target_euid_spec_version"],
                            "external_reference_euid": ref["external_reference_euid"],
                            "lineage_euid": assertion.euid,
                            "relationship_type": assertion.relationship_type,
                            "parent_euid": obj.euid,
                            "child_euid": ref["external_reference_euid"],
                            "created_at": iso(assertion.created_dt),
                        }
                    )
                props = (
                    {}
                    if action_root and obj.uid == root.uid
                    else inventory_properties(node["properties"])
                )
                node.update(
                    properties=props,
                    presentation={},
                    external_refs=[],
                    external_identifiers=[],
                )
                if scoped or action_root or obj.category == "reference":
                    node["display_label"] = obj.euid
            position, geometry = props.get("position"), props.get("geometry")
            node.update(
                name=node["display_label"] if directional else obj.name,
                record_revision=obj.record_revision,
                geometry=geometry,
                position=position,
                platform=props.get("platform"),
                fixed_position=obj.type in {"well", "rack-slot"},
                object_url=f"/objects/{obj.euid}",
            )
            nodes[obj.euid] = node
        receipt_ids = {
            meta["operation_receipt_euid"]
            for edge in lineages
            if (meta := labware_edge(edge)).get("operation_receipt_euid")
            and not meta.get("operation_id")
        }
        operations = {}
        if receipt_ids and not directional:
            receipts = self.session.scalars(
                select(generic_instance).where(
                    *self._scope(generic_instance),
                    generic_instance.euid.in_(receipt_ids),
                    generic_instance.type == "operation",
                    generic_instance.is_deleted.is_(False),
                )
            )
            operations = {obj.euid: properties(obj)["operation_id"] for obj in receipts}
        for edge in lineages:
            if edge.relationship_type in ORGANIZATIONAL and not (
                action_root
                and edge.parent_instance_uid == root.uid
                and edge.relationship_type == OPERATION_OUTPUT
            ):
                continue
            meta = labware_edge(edge)
            if directional:
                # Caller-supplied command keys and labels can encode order
                # information. Group by the actual native operation receipt.
                meta = {
                    "operation_id": meta.get("operation_receipt_euid"),
                    "operation_receipt_euid": meta.get("operation_receipt_euid"),
                    "state": meta.get("state"),
                }
            if meta.get("operation_receipt_euid") in operations:
                meta = {
                    **meta,
                    "operation_id": operations[meta["operation_receipt_euid"]],
                }
            parent, child = (
                by_uid[edge.parent_instance_uid],
                by_uid[edge.child_instance_uid],
            )
            closure = None
            history_available = True
            if edge.relationship_type in PLACEMENTS:
                try:
                    closure = placement_end(self.session, edge)
                    if closure and as_of is not None and closure["at"] > as_of:
                        closure = None
                        meta = {**meta, "state": "active"}
                    if directional and closure:
                        closure["operation_id"] = closure["operation_receipt_euid"]
                except ValueError as exc:
                    diagnostics.append(
                        diagnostic("placement_history_unavailable", str(exc), edge.euid)
                    )
                    history_available = False
                    if as_of is not None:
                        meta = {**meta, "state": None}
            data = {
                "id": edge.euid,
                "euid": edge.euid,
                "service_id": "bloom",
                "record_revision": edge.record_revision,
                "source": child.euid,
                "target": parent.euid,
                "parent_euid": parent.euid,
                "child_euid": child.euid,
                "relationship_type": edge.relationship_type,
                "created_at": iso(edge.created_dt),
                "operation_id": meta.get("operation_id"),
                "operation_receipt_euid": meta.get("operation_receipt_euid"),
                "closed_at": iso(closure["at"]) if closure else None,
                "closed_by_operation_id": closure["operation_id"] if closure else None,
                "closing_history": closure["history"] if closure else None,
                "position": nodes[parent.euid]["position"]
                if edge.relationship_type == PLACEMENT
                else None,
                "state": meta.get("state"),
                "history_available": history_available,
                "object_url": f"/objects/{edge.euid}",
            }
            edges.append(data)
            events.append(
                {
                    "id": f"lineage:{edge.euid}:created",
                    "kind": "created",
                    "edge_euid": edge.euid,
                    "at": edge.created_dt,
                    "operation_id": meta.get("operation_id"),
                    "operation_receipt_euid": meta.get("operation_receipt_euid"),
                    "label": meta.get("operation"),
                    "history": None,
                }
            )
            if closure:
                events.append(
                    {
                        "id": f"lineage:{edge.euid}:closed",
                        "kind": "placement_closed",
                        "edge_euid": edge.euid,
                        "at": closure["at"],
                        "operation_id": closure["operation_id"],
                        "operation_receipt_euid": closure["operation_receipt_euid"],
                        "label": "Placement changed",
                        "history": closure["history"],
                    }
                )
        grouped = {}
        for event in events:
            # An ungrouped event is identified by its actual lineage event, never
            # promoted into a fictional operation by timestamp coalescing.
            key = (
                ("operation", event["operation_id"])
                if event["operation_id"]
                else ("event", event["id"])
            )
            grouped.setdefault(key, []).append(event)
        ordered = sorted(
            grouped.values(),
            key=lambda items: (
                max(e["at"] for e in items),
                min(e["id"] for e in items),
            ),
        )
        changes, event_frames = [], {}
        for index, items in enumerate(ordered):
            operation_id = items[0]["operation_id"]
            for event in items:
                event_frames[event["id"]] = index
            changes.append(
                {
                    "index": index,
                    "operation_id": operation_id,
                    "at": iso(max(event["at"] for event in items)),
                    "first_recorded_at": iso(min(event["at"] for event in items)),
                    "label": next(
                        (event["label"] for event in items if event["label"]),
                        "Recorded lineage change",
                    ),
                    "grouping": "native_operation"
                    if operation_id
                    else "unattributed_native_event",
                    "events": [{**event, "at": iso(event["at"])} for event in items],
                }
            )
        unattributed = sum(
            change["grouping"] == "unattributed_native_event" for change in changes
        )
        if unattributed:
            diagnostics.append(
                diagnostic(
                    "unattributed_events",
                    f"{unattributed} native relationship changes lack operation attribution; shown as separate events",
                )
            )
        birth = defaultdict(list)
        last_membership = {}
        for edge in edges:
            edge["first_frame"] = event_frames[f"lineage:{edge['euid']}:created"]
            edge["last_active_frame"] = event_frames.get(
                f"lineage:{edge['euid']}:closed"
            )
            birth[edge["parent_euid"]].append(edge["first_frame"])
            birth[edge["child_euid"]].append(edge["first_frame"])
            if edge["relationship_type"] == FIXED_MEMBERSHIP:
                parent = edge["parent_euid"]
                last_membership[parent] = max(
                    last_membership.get(parent, 0), edge["first_frame"]
                )
        for euid, node in nodes.items():
            node["first_frame"] = min(birth[euid]) if birth[euid] else None
        untimed = [euid for euid, node in nodes.items() if node["first_frame"] is None]
        show_inventory = not directional or not changes
        if untimed:
            diagnostics.append(
                diagnostic(
                    "undated_inventory",
                    "Undated inventory has no recorded relationship time."
                    if show_inventory
                    else "Undated inventory is excluded from recorded playback.",
                )
            )
        frames = []
        steps = (
            changes
            if changes
            else [
                {
                    "index": 0,
                    "at": None,
                    "operation_id": None,
                    "label": "No recorded relationship changes",
                    "events": [],
                }
            ]
        )
        for step in steps:
            index = step["index"]
            visible_nodes = {
                euid: node
                for euid, node in nodes.items()
                if (
                    show_inventory
                    if node["first_frame"] is None
                    else node["first_frame"] <= index
                )
            }
            visible_edges = [edge for edge in edges if edge["first_frame"] <= index]
            active, historical, unknown = [], [], []
            for edge in visible_edges:
                if edge["relationship_type"] not in PLACEMENTS:
                    continue
                if not edge["history_available"]:
                    unknown.append(edge["euid"])
                elif (
                    edge["last_active_frame"] is not None
                    and edge["last_active_frame"] <= index
                ):
                    historical.append(edge["euid"])
                else:
                    active.append(edge["euid"])
            layout = layout_positions(
                visible_nodes,
                visible_edges,
                set(active),
                complete=complete,
                pending={key for key, last in last_membership.items() if last > index},
                replay=as_of is not None,
                selected_position=(root.euid, focus_euid) if scoped else None,
            )
            parallel = parallel_lane_positions(visible_nodes, layout)
            qc_states = {}
            for edge in visible_edges:
                if edge["relationship_type"] not in {
                    "measurement_of_well",
                    "measurement_of_material",
                }:
                    continue
                outcome = (
                    visible_nodes[edge["child_euid"]]["properties"]
                    .get("measurement", {})
                    .get("outcome")
                )
                if outcome in {"pass", "fail"}:
                    for euid in (edge["parent_euid"], edge["child_euid"]):
                        qc_states[euid] = (
                            outcome
                            if euid not in qc_states or qc_states[euid] == outcome
                            else "ambiguous"
                        )
            frames.append(
                {
                    **layout,
                    "index": index,
                    "at": step["at"],
                    "label": step["label"],
                    "operation_id": step["operation_id"],
                    "parallel_lanes": parallel,
                    "visible_node_euids": list(visible_nodes),
                    "visible_edge_euids": [edge["euid"] for edge in visible_edges],
                    "active_placement_euids": active,
                    "historical_placement_euids": historical,
                    "unknown_placement_euids": unknown,
                    "untimed_node_euids": untimed if show_inventory else [],
                    "qc_states": qc_states,
                }
            )
        return {
            "contract": CONTRACT,
            "service_id": "bloom",
            "elements": {
                "nodes": [{"data": node} for node in nodes.values()],
                "edges": [{"data": edge} for edge in edges],
            },
            "changes": changes,
            "frames": frames,
            "external_references": external_references,
            "diagnostics": diagnostics,
            "warnings": sorted(
                {item["message"] for item in diagnostics + frames[-1]["diagnostics"]}
            ),
            "meta": {
                "start_euid": root.euid,
                "root_name": nodes[root.euid]["name"],
                "truncated": truncated,
                "depth": depth,
                "parent_depth": parent_depth,
                "focus_euid": focus_euid,
                "material_focus_euid": material_focus_euid,
                "tube_euid": tube_euid,
                "biospecimen_euid": biospecimen_euid,
                "as_of": iso(as_of),
                "request_access": "unavailable",
                "operation_identity": "receipt_euid" if directional else "operation_id",
                "max_nodes": max_nodes,
                "deployment_issuer": self.service.owner_repo_name,
                "tenant_id": str(self.service.tenant_id),
                "arrow_direction": "child_to_parent",
                "clock": "recorded_relationship_history",
                "time_order": "older_left",
                "node_fields": "current_native_revision",
                "read_only": True,
                "history_available": all(edge["history_available"] for edge in edges),
                "history_boundary": history_boundary,
            },
        }

    def catalog_chain(self, run):
        """Return native owner assertions linked to the sequencing run."""
        relationships = {
            "demonstration_catalog_input",
            "catalog_analysis_uses_input",
            "catalog_controller_results",
            "catalog_result_report",
        }
        result, pending, seen = [], [(run, [])], set()
        references = ExternalReferenceService(self.session)
        while pending:
            source, path = pending.pop()
            if source.euid in seen:
                continue
            seen.add(source.euid)
            cursor = None
            while True:
                page = references.list_for_source(source, limit=100, cursor=cursor)
                for reference in page["items"]:
                    result.append(
                        {
                            "source_euid": source.euid,
                            "association_edge_euids": list(path),
                            "reference": reference,
                            "biological_derivation_claim": False,
                        }
                    )
                cursor = page["page"]["next_cursor"]
                if cursor is None:
                    break
            for edge in self.service._lineages_from_parent(source):
                if (
                    edge.relationship_type in relationships
                    and edge.child_instance.category != "reference"
                ):
                    pending.append((edge.child_instance, [*path, edge.euid]))
        return result

    def _pool_inputs(self, pool_euid):
        pool = self.service._require(pool_euid)
        if (pool.category, pool.type) != ("material", "pool"):
            raise ValueError("Manifest root must be a pool material portion")
        errors, rows = [], []
        seen_libraries = set()

        def parents(obj, relation):
            return self.service._lineages_to_child(obj, relation)

        def specimen_paths(obj, path=(), stack=()):
            if obj.euid in stack:
                raise ValueError("Cycle in material provenance")
            links = parents(obj, DERIVED)
            if obj.type == "specimen" and not links:
                holder, holding_edges = owner(obj)
                return [
                    {
                        "specimen_euid": obj.euid,
                        "specimen_holder_euid": holder.euid
                        if holder is not None
                        else None,
                        "edge_euids": [*path, *holding_edges],
                    }
                ]
            if obj.type == "control" and not links:
                holder, holding_edges = owner(obj)
                return [
                    {
                        "specimen_euid": None,
                        "control_material_euid": obj.euid,
                        "control_role": properties(obj).get("control_role"),
                        "control_identity": properties(obj).get("control_identity"),
                        "specimen_holder_euid": holder.euid
                        if holder is not None
                        else None,
                        "edge_euids": [*path, *holding_edges],
                    }
                ]
            if (obj.type, obj.subtype) == ("sample", "gdna") and not links:
                holder, holding_edges = owner(obj)
                if holder is not None and holder.type == "tube":
                    return [
                        {
                            "specimen_euid": None,
                            "input_material_euid": obj.euid,
                            "specimen_holder_euid": holder.euid,
                            "edge_euids": [*path, *holding_edges],
                        }
                    ]
            if not links:
                errors.append(
                    f"{obj.euid}: material ancestry does not reach a specimen"
                )
            return [
                p
                for edge in links
                for p in specimen_paths(
                    edge.parent_instance, (*path, edge.euid), (*stack, obj.euid)
                )
            ]

        def owner(obj):
            links = parents(obj, HOLD)
            if len(links) != 1:
                errors.append(f"{obj.euid}: expected exactly one owning holder")
                return None, []
            return links[0].parent_instance, [links[0].euid]

        def fixed_plate(well):
            if well is None:
                return None
            links = [
                e
                for e in parents(well, "contains")
                if e.parent_instance.type == "plate"
            ]
            if len(links) != 1:
                errors.append(f"{well.euid}: expected one fixed plate")
                return None
            return {
                "plate_euid": links[0].parent_instance.euid,
                "well_euid": well.euid,
                "address": properties(well).get("position"),
                "membership_edge_euid": links[0].euid,
            }

        def visit(obj, path=(), stack=(), as_of=None):
            if obj.euid in stack:
                raise ValueError("Cycle in pool ancestry")
            if obj.type == "pool":
                from bloom_lims.domain.pool_history import parent_edges_at

                links, unresolved = parent_edges_at(self.service, obj, as_of)
                errors.extend(
                    f"{euid}: historical pool membership unresolved"
                    for euid in unresolved
                )
                if not links:
                    errors.append(f"{obj.euid}: pool has no recorded inputs")
                for edge in links:
                    visit(
                        edge.parent_instance,
                        (*path, edge.euid),
                        (*stack, obj.euid),
                        edge.created_dt,
                    )
                return
            indices = parents(obj, "indexed_with")
            if not indices:
                links = parents(obj, DERIVED)
                if not links:
                    errors.append(f"{obj.euid}: pool ancestry has no indexed library")
                for edge in links:
                    visit(edge.parent_instance, (*path, edge.euid), (*stack, obj.euid))
                return
            key = (obj.euid, path)
            if key in seen_libraries:
                return
            seen_libraries.add(key)
            first_issue = len(errors)
            library_well, holding_edges = owner(obj)
            if properties(obj).get("platform") != properties(pool).get("platform"):
                errors.append(f"{obj.euid}: library and pool platforms differ")
            reagent = indices[0].parent_instance if len(indices) == 1 else None
            if reagent is None:
                errors.append(
                    f"{obj.euid}: expected exactly one index reagent association"
                )
            reagent_well, reagent_edges = (
                owner(reagent) if reagent is not None else (None, [])
            )
            index_identity = (
                properties(reagent).get("sequencing_index")
                if reagent is not None
                else None
            )
            if not index_identity:
                errors.append(f"{obj.euid}: sequencing index identity unavailable")
            specimens = specimen_paths(obj)
            source_well_links = (
                parents(library_well, "index_source_well")
                if library_well is not None
                else []
            )
            matching = [
                edge
                for edge in source_well_links
                if reagent_well is not None
                and edge.parent_instance.euid == reagent_well.euid
            ]
            if len(matching) != 1:
                errors.append(
                    f"{obj.euid}: reagent well to library well provenance is missing or ambiguous"
                )
            rows.append(
                {
                    "library_euid": obj.euid,
                    "library_name": obj.name,
                    "platform": properties(obj).get("platform"),
                    "library_location": fixed_plate(library_well),
                    "specimens": specimens,
                    "index_reagent_euid": reagent.euid if reagent is not None else None,
                    "index_location": fixed_plate(reagent_well),
                    "sequencing_index": index_identity,
                    "pool_path_edge_euids": list(path),
                    "index_edge_euids": [edge.euid for edge in [*indices, *matching]],
                    "holding_edge_euids": holding_edges + reagent_edges,
                    "qc_releases": [
                        {
                            "result_euid": e.parent_instance.euid,
                            "edge_euid": e.euid,
                            "measurement": properties(e.parent_instance).get(
                                "measurement"
                            ),
                        }
                        for e in parents(obj, "released_by_qc")
                    ],
                }
            )
            rows[-1]["lineage_issues"] = errors[first_issue:]

        visit(pool)
        holder, holder_edges = owner(pool)
        return pool, holder, holder_edges, rows, errors

    def pre_run_scope(self, request, sheet_rows=None):
        """Project physical pool inputs in one operator-specified demultiplexing scope."""
        pools, members, issues = [], {}, []
        pool_euids = request["pool_material_euids"]
        if len(set(pool_euids)) != len(pool_euids):
            raise ValueError("Supply each pool once within a demultiplexing scope")
        platform = None
        for pool_euid in pool_euids:
            pool, holder, holding_edges, rows, errors = self._pool_inputs(pool_euid)
            pool_platform = properties(pool).get("platform")
            if not pool_platform or (
                platform is not None and platform != pool_platform
            ):
                raise ValueError(
                    "All pools in a demultiplexing scope must have the same recorded platform"
                )
            platform = pool_platform
            pools.append(
                {
                    "pool_euid": pool.euid,
                    "pool_revision": pool.record_revision,
                    "holder_euid": holder.euid if holder else None,
                    "holding_edge_euids": holding_edges,
                }
            )
            issues.extend(
                {
                    "code": "incomplete_pool_lineage",
                    "pool_euid": pool_euid,
                    "detail": issue,
                }
                for issue in sorted(set(errors))
            )
            for row in rows:
                key = row["library_euid"]
                if key not in members:
                    members[key] = {
                        k: v for k, v in row.items() if k != "pool_path_edge_euids"
                    }
                    members[key]["contributions"] = []
                members[key]["contributions"].append(
                    {
                        "pool_euid": pool_euid,
                        "pool_path_edge_euids": row["pool_path_edge_euids"],
                    }
                )

        from bloom_lims.domain.pool_policy import governs

        if governs(self.service, [self.service._require(e) for e in pool_euids]):
            for member in members.values():
                try:
                    effective_index(platform, member["sequencing_index"])
                except ValueError as exc:
                    issues.append(
                        {
                            "code": "index_sequence_unresolved",
                            "library_euid": member["library_euid"],
                            "detail": str(exc),
                        }
                    )
        else:
            # Use physical sequences, not editable index labels. Each call describes
            # one scope supplied by the operator. A different lane/run is a separate call.
            fields = SEQUENCE_FIELDS.get(platform)
            shared = defaultdict(list)
            barcode_labels = defaultdict(list)
            if fields is None:
                issues.append(
                    {"code": "index_format_unconfirmed", "platform": platform}
                )
            for member in members.values():
                identity = member["sequencing_index"]
                if fields is None:
                    continue
                index = identity if isinstance(identity, dict) else {}
                sequences = tuple(
                    str(index.get(field) or "").strip().upper() for field in fields
                )
                if any(
                    not sequence or set(sequence) - set("ACGT")
                    for sequence in sequences
                ):
                    issues.append(
                        {
                            "code": "index_sequence_unresolved",
                            "library_euid": member["library_euid"],
                        }
                    )
                else:
                    shared[sequences].append(member["library_euid"])
                label_field = LABEL_FIELDS.get(platform)
                if label_field and index.get(label_field):
                    barcode_labels[str(index[label_field]).strip().casefold()].append(
                        member["library_euid"]
                    )
                if platform == "ULTIMA" and (
                    index.get("Index2_Barcode_Num")
                    or index.get("Index2_Barcode_Sequence")
                ):
                    issues.append(
                        {
                            "code": "secondary_index_profile_unconfirmed",
                            "library_euid": member["library_euid"],
                        }
                    )
            for sequences, libraries in sorted(shared.items()):
                if len(libraries) > 1:
                    issues.append(
                        {
                            "code": "shared_index_in_scope",
                            "sequences": list(sequences),
                            "library_euids": sorted(libraries),
                        }
                    )
            for label, libraries in sorted(barcode_labels.items()):
                if len(libraries) > 1:
                    issues.append(
                        {
                            "code": "shared_barcode_label_in_scope",
                            "barcode_id": label,
                            "library_euids": sorted(libraries),
                        }
                    )
        excluded = request.get("excluded_library_euids", [])
        if len(set(excluded)) != len(excluded):
            raise ValueError("Supply each excluded library once")
        for euid in excluded:
            library = self.service._require(euid)
            if (library.category, library.type) != (
                "material",
                "library",
            ) or properties(library).get("platform") != platform:
                raise ValueError(
                    "An exclusion must identify a library of the scope's platform"
                )
            if euid in members:
                issues.append(
                    {
                        "code": "excluded_library_physically_present",
                        "library_euid": euid,
                    }
                )
        if sheet_rows is not None:
            by_library = defaultdict(list)
            by_row = defaultdict(list)
            for row in sheet_rows:
                library = self.service._require(row["library_euid"])
                if (
                    library.category,
                    library.type,
                    properties(library).get("platform"),
                ) != ("material", "library", platform):
                    raise ValueError(
                        "Each sheet row must explicitly map to a library of the scope's platform"
                    )
                by_library[library.euid].append(row)
                by_row[row["row_key"]].append(library.euid)
                if library.euid not in members:
                    issues.append(
                        {
                            "code": "sheet_library_absent_from_pool",
                            "library_euid": library.euid,
                        }
                    )
                    for euid, member in members.items():
                        if index_match(
                            platform,
                            row["sequencing_index"],
                            member["sequencing_index"],
                        ):
                            issues.append(
                                {
                                    "code": "unplanned_sheet_member_shares_index",
                                    "library_euid": euid,
                                    "row_key": row["row_key"],
                                }
                            )
            for row_key, libraries in by_row.items():
                if len(libraries) > 1:
                    issues.append(
                        {
                            "code": "duplicate_sheet_row_key",
                            "row_key": row_key,
                            "library_euids": libraries,
                        }
                    )
            for euid, member in members.items():
                matches = by_library[euid]
                if len(matches) != 1:
                    issues.append(
                        {
                            "code": "ambiguous_sheet_member"
                            if matches
                            else "missing_sheet_member",
                            "library_euid": euid,
                        }
                    )
                elif not index_match(
                    platform, matches[0]["sequencing_index"], member["sequencing_index"]
                ):
                    issues.append(
                        {
                            "code": "sheet_index_differs",
                            "library_euid": euid,
                            "row_key": matches[0]["row_key"],
                        }
                    )
        return {
            "contract": "bloom.pre-run-pool-scope/v1",
            "demux_scope": request["demux_scope"],
            "platform": platform,
            "pools": pools,
            "members": [members[k] for k in sorted(members)],
            "excluded_library_euids": excluded,
            "sheet_rows": sheet_rows,
            "issues": issues,
        }

    def manifest(self, pool_euid):
        pool, holder, holder_edges, rows, errors = self._pool_inputs(pool_euid)
        run_rows = []
        parents = self.service._lineages_to_child
        for pool_run in self.service._lineages_from_parent(pool, "run_pool"):
            run = pool_run.child_instance
            record = {
                "run_euid": run.euid,
                "name": run.name,
                "platform": properties(run).get("platform"),
                "pool_edge_euid": pool_run.euid,
            }
            for relation, key in [
                ("run_flowcell", "flowcell"),
                ("run_sequencer", "sequencer"),
            ]:
                links = parents(run, relation)
                if not links or (key == "sequencer" and len(links) != 1):
                    errors.append(f"{run.euid}: expected exactly one {key}")
                if key == "flowcell":
                    record["registered_carriers"] = [
                        {
                            "carrier_euid": link.parent_instance.euid,
                            "registration_edge_euid": link.euid,
                        }
                        for link in links
                    ]
                record[key + "_euid"] = (
                    links[0].parent_instance.euid if len(links) == 1 else None
                )
                record[key + "_edge_euid"] = links[0].euid if len(links) == 1 else None
            if record["flowcell_euid"] is not None:
                flowcell = self.service._require(record["flowcell_euid"])
                pool_links = [
                    edge
                    for edge in parents(flowcell, "flowcell_pool")
                    if edge.parent_instance.euid == pool.euid
                ]
                if len(pool_links) != 1:
                    errors.append(
                        f"{run.euid}: flowcell-to-pool relationship is missing or ambiguous"
                    )
                record["flowcell_pool_edge_euid"] = (
                    pool_links[0].euid if len(pool_links) == 1 else None
                )
            from bloom_lims.domain.pool_history import historic_members

            record["membership_evidence"] = historic_members(self.service, pool, run)
            run_rows.append(record)
            record["catalog_examples"] = self.catalog_chain(run)
        if not run_rows:
            errors.append(f"{pool.euid}: no sequencing run is associated with the pool")
        return {
            "contract": "bloom.pool-manifest/v2",
            "purpose": "traceability",
            "library_membership_basis": "current_physical_pool",
            "pool_euid": pool.euid,
            "pool_holder_euid": holder.euid if holder is not None else None,
            "pool_holding_edge_euids": holder_edges,
            "platform": properties(pool).get("platform"),
            "complete": not errors,
            "issues": sorted(set(errors)),
            "libraries": rows,
            "runs": run_rows,
        }


def inventory_properties(props):
    """Expose only the physical fields used by the directional inventory view."""
    visible = {}
    for key, names in (
        ("geometry", ("rows", "columns", "row_labels", "column_labels")),
        ("position", ("row", "column")),
        ("measurement", ("outcome",)),
    ):
        value = props.get(key)
        if isinstance(value, dict):
            visible[key] = {name: value[name] for name in names if name in value}
    if isinstance(props.get("platform"), str):
        visible["platform"] = props["platform"]
    return visible


def layout_positions(
    nodes, edges, active_placements, *, complete, pending, replay, selected_position
):
    """Render recorded nested containment; visual spacing never assigns a slot."""
    positions, panels, parent_of, diagnostics = {}, {}, {}, []
    occupants, uncertain, conflicts = defaultdict(list), set(), set()
    plate_coverage = {}

    def issue(code, euid, message):
        diagnostics.append(diagnostic(code, f"{euid}: {message}", euid))

    for edge in edges:
        child, parent = edge["child_euid"], edge["parent_euid"]
        relation = edge["relationship_type"]
        if relation == PLACEMENT and not edge["history_available"]:
            uncertain.add(parent)
            issue(
                "placement_history_unavailable",
                parent,
                "The closing revision is unavailable. Occupancy is unknown.",
            )
        if relation in {FIXED_MEMBERSHIP, HOLD} or edge["euid"] in active_placements:
            if relation in {HOLD, PLACEMENT}:
                occupants[parent].append(child)
            if child in parent_of and parent_of[child] != parent:
                conflicts.update((child, parent))
                if parent_of[child] is not None:
                    conflicts.add(parent_of[child])
                issue(
                    "ambiguous_containment",
                    child,
                    "Ambiguous active containment. No containing group is inferred.",
                )
                parent_of[child] = None
            else:
                parent_of[child] = parent

    def geometry_for(node):
        geometry = node["geometry"]
        if not isinstance(geometry, dict):
            return None
        for key in ("row_labels", "column_labels"):
            labels = geometry.get(key)
            if (
                not isinstance(labels, list)
                or not labels
                or not all(isinstance(value, str) and value for value in labels)
                or len(set(labels)) != len(labels)
            ):
                return None
        return geometry

    def root_for(euid):
        path = set()
        while parent_of.get(euid) is not None:
            if euid in path:
                raise ValueError("Cycle in active containment")
            path.add(euid)
            euid = parent_of[euid]
        return euid

    groups, children, slot_users = (
        defaultdict(list),
        defaultdict(list),
        defaultdict(list),
    )
    group_for = {}
    for euid in nodes:
        root = root_for(euid)
        if nodes[root]["category"] == "container":
            group_for[euid] = root
            groups[root].append(euid)
        if parent_of.get(euid):
            children[parent_of[euid]].append(euid)
    for edge in edges:
        if (
            edge["euid"] in active_placements
            and nodes[edge["parent_euid"]]["type"] == "rack-slot"
        ):
            slot_users[edge["parent_euid"]].append(edge["child_euid"])
    panel_types = {"plate", "rack", "box", "freezer"}
    sizes = {}

    def dimensions(euid):
        if euid in sizes:
            return sizes[euid]
        node = nodes[euid]
        if node["type"] in {"box", "freezer"}:
            parts = [dimensions(child) for child in children[euid]]
            size = (
                max(580, sum(w + 60 for w, h in parts) + 80),
                max(250, max((h for w, h in parts), default=0) + 140),
            )
        elif node["type"] in {"plate", "rack"}:
            geometry = geometry_for(node)
            if geometry is not None:
                size = (
                    len(geometry["column_labels"]) * 80 + 100,
                    len(geometry["row_labels"]) * 80 + 120,
                )
            elif node["subtype"] == "unassigned-rack":
                count = sum(len(slot_users[child]) for child in children[euid])
                size = (580, max(250, 170 + ((count + 4) // 5) * 90))
            else:
                size = (580, 220)
        else:
            size = (200, 140)
        sizes[euid] = size
        return size

    def draw(euid, left, top):
        node = nodes[euid]
        if node["type"] not in panel_types:
            positions[euid] = {"x": left + 100, "y": top + 70}
            return
        width, height = dimensions(euid)
        geometry = geometry_for(node)
        unassigned = node["subtype"] == "unassigned-rack"
        panels[euid] = {
            "x": left + width / 2,
            "y": top + height / 2,
            "width": width,
            "height": height,
            "geometry": geometry,
            "unassigned": unassigned,
            "header": {"x": left + 24, "y": top + 28},
        }
        positions[euid] = dict(panels[euid]["header"])
        if node["type"] in {"box", "freezer"}:
            cursor = left + 60
            for child in children[euid]:
                draw(child, cursor, top + 85)
                cursor += dimensions(child)[0] + 60
            return
        addresses = {}
        if geometry is None and not unassigned:
            issue(
                "geometry_unavailable",
                euid,
                "Valid geometry is unavailable. No physical positions are inferred.",
            )
        invalid = euid in conflicts
        for child in children[euid]:
            position = nodes[child]["position"]
            if (
                geometry is not None
                and nodes[child]["fixed_position"]
                and isinstance(position, dict)
            ):
                rows, columns = geometry["row_labels"], geometry["column_labels"]
                row, column = position.get("row"), position.get("column")
                if row not in rows or column not in columns:
                    invalid = True
                    conflicts.add(child)
                    issue(
                        "invalid_position", child, f"Address outside {euid} geometry."
                    )
                    continue
                if (row, column) in addresses:
                    invalid = True
                    previous = addresses[(row, column)]
                    conflicts.update((previous, child))
                    positions.pop(previous, None)
                    issue(
                        "duplicate_position",
                        euid,
                        f"Duplicate persisted position {row}{column}.",
                    )
                    continue
                addresses[(row, column)] = child
                positions[child] = {
                    "x": left + 80 + columns.index(column) * 80,
                    "y": top + 105 + rows.index(row) * 80,
                }
            elif (
                unassigned and nodes[child]["type"] == "rack-slot" and position is None
            ):
                positions[child] = {"x": left + 100, "y": top + 80}
            else:
                invalid = True
                uncertain.add(child)
                issue(
                    "position_unavailable",
                    child,
                    "Fixed position unavailable. No assigned location is inferred.",
                )
        if unassigned:
            expected = 1
            observed = sum(
                nodes[key]["subtype"] == "multiple-occupant-rack-slot"
                for key in children[euid]
            )
        elif geometry is None:
            expected, observed = None, 0
        else:
            expected = len(geometry["row_labels"]) * len(geometry["column_labels"])
            observed = len(addresses)
        plate_coverage[euid] = {
            "expected": expected,
            "observed": observed,
            "complete": expected is not None
            and observed == expected
            and euid in complete
            and euid not in pending
            and not invalid,
        }
        if selected_position is not None and selected_position[0] == euid:
            # The owner deliberately returned one well. The other addresses
            # are outside the request, even when this is a dated replay.
            present = selected_position[1] in addresses.values()
            plate_coverage[euid].update(
                scope="selected_position",
                selected_position_complete=present
                and not invalid
                and euid not in pending,
            )
            if euid in pending:
                issue(
                    "positions_pending",
                    euid,
                    "Selected position not yet recorded in this frame.",
                )
            elif not present and not invalid:
                issue(
                    "position_unavailable",
                    euid,
                    "Selected position unavailable in this frame.",
                )
            return
        if euid in pending or (
            replay and euid in complete and expected is not None and observed < expected
        ):
            issue(
                "positions_pending",
                euid,
                "Membership is incomplete at this point in the recorded history.",
            )
        elif euid not in complete:
            issue(
                "positions_unloaded",
                euid,
                "The projection does not include the full membership.",
            )
        elif expected is not None and observed != expected:
            issue(
                "position_count_mismatch",
                euid,
                f"Expected {expected} positions and observed {observed} distinct addresses.",
            )

    roots = [node for euid, node in nodes.items() if not parent_of.get(euid)]
    stride = max(
        1200, max((dimensions(node["euid"])[0] for node in roots), default=0) + 140
    )
    stage_slots = defaultdict(int)
    for node in sorted(
        roots,
        key=lambda item: (
            item["first_frame"] if item["first_frame"] is not None else -1,
            item["euid"],
        ),
    ):
        stage = node["first_frame"] if node["first_frame"] is not None else -1
        track = 3600 if node["platform"] == "ONT" else 0
        key = (stage, track)
        draw(node["euid"], stage * stride, track + stage_slots[key])
        stage_slots[key] += dimensions(node["euid"])[1] + 140
    for slot, tubes in slot_users.items():
        if slot not in positions:
            issue("slot_unavailable", slot, "Active placement has no renderable slot.")
            continue
        for index, tube in enumerate(sorted(tubes)):
            if nodes[slot]["subtype"] == "multiple-occupant-rack-slot":
                panel = panels.get(parent_of.get(slot))
                if panel is not None:
                    positions[tube] = {
                        "x": panel["x"] - panel["width"] / 2 + 80 + (index % 5) * 100,
                        "y": panel["y"] - panel["height"] / 2 + 160 + (index // 5) * 90,
                    }
            else:
                positions[tube] = dict(positions[slot])
    for edge in edges:
        if edge["relationship_type"] == HOLD and edge["parent_euid"] in positions:
            holder = positions[edge["parent_euid"]]
            positions[edge["child_euid"]] = {"x": holder["x"], "y": holder["y"] + 12}
    for edge in edges:
        if (
            edge["relationship_type"] == "measurement_of_well"
            and edge["parent_euid"] in positions
        ):
            well = positions[edge["parent_euid"]]
            positions[edge["child_euid"]] = {"x": well["x"] + 35, "y": well["y"] - 28}
    for offset, euid in enumerate(sorted(set(nodes) - positions.keys())):
        positions[euid] = {"x": -1400, "y": 100 + offset * 80}
        issue(
            "outside_labware",
            euid,
            "Displayed outside labware because its recorded position is unavailable.",
        )
    position_states = {}
    unloaded = set()
    for key, node in nodes.items():
        if not node["fixed_position"]:
            continue
        present = occupants[key]
        if len(present) > 1 and node["subtype"] != "multiple-occupant-rack-slot":
            conflicts.add(key)
            issue(
                "occupancy_conflict", key, "Multiple active holdings at one position."
            )
        if key in conflicts:
            state = "conflict"
        elif key in uncertain:
            state = "unknown"
        elif key not in complete:
            state = "unknown"
            unloaded.add(parent_of.get(key) or key)
        else:
            state = "occupied" if present else "empty"
        position_states[key] = {
            "state": state,
            "occupant_euids": sorted(set(present)),
        }
    for key in sorted(unloaded):
        issue(
            "occupancy_unloaded", key, "Some position contents are outside this view."
        )
    return {
        "positions": positions,
        "panels": panels,
        "groups": dict(groups),
        "group_for": group_for,
        "parent_of": parent_of,
        "position_states": position_states,
        "plate_coverage": plate_coverage,
        "empty_position_euids": [
            key for key, value in position_states.items() if value["state"] == "empty"
        ],
        "node_lanes": {euid: "containers" for euid in nodes},
        "lanes": [],
        "stage_y": -180,
        "diagnostics": diagnostics,
    }


def parallel_lane_positions(nodes, layout):
    positions, panels = layout["positions"], layout["panels"]
    materials = {
        euid: point
        for euid, point in positions.items()
        if nodes[euid]["category"] == "material"
    }
    extents = [
        (point["x"] - 120, point["x"] + 120, point["y"] - 80, point["y"] + 80)
        for euid, point in positions.items()
        if euid not in materials
    ]
    extents += [
        (
            panel["x"] - panel["width"] / 2,
            panel["x"] + panel["width"] / 2,
            panel["y"] - panel["height"] / 2,
            panel["y"] + panel["height"] / 2,
        )
        for panel in panels.values()
    ]
    if not extents:
        extents = [
            (point["x"] - 120, point["x"] + 120, point["y"] - 80, point["y"] + 80)
            for point in positions.values()
        ]
    left, right = (
        min(point[0] for point in extents) - 120,
        max(point[1] for point in extents) + 120,
    )
    top, bottom = (
        min(point[2] for point in extents) - 100,
        max(point[3] for point in extents) + 100,
    )
    material_top = min((point["y"] for point in materials.values()), default=0)
    shift = bottom + 250 - material_top
    shifted = {
        euid: {"x": point["x"], "y": point["y"] + shift}
        for euid, point in materials.items()
    }
    content_bottom = (
        max((point["y"] for point in shifted.values()), default=bottom + 350) + 120
    )

    def lane(key, label, low, high):
        return {
            "id": key,
            "label": label,
            "x": (left + right) / 2,
            "y": (low + high) / 2,
            "width": right - left,
            "height": high - low,
        }

    return {
        "positions": {**positions, **shifted},
        "panels": panels,
        "stage_y": top - 120,
        "node_lanes": {
            euid: "contents" if euid in materials else "containers" for euid in nodes
        },
        "lanes": [
            lane("containers", "CONTAINERS AND LINKED RECORDS", top, bottom),
            lane("contents", "MATERIAL PORTIONS", bottom + 160, content_bottom),
        ],
    }


class LabwareQueryDefinition(DefinitionModel):
    start_euid: str = Field(min_length=1)
    depth: int = Field(ge=0, le=12)
    max_nodes: int = Field(ge=1, le=2000)


class LabwareQueryParameters(DefinitionModel):
    pass


def labware_query_executors(*, domain_code: str, owner_repo_name: str):
    from bloom_lims.domain.labware import LabwareService

    def execute(session, specification, parameters, principal, owner):
        if owner != owner_repo_name:
            raise PermissionError(
                "Saved labware query issuer does not match the configured Bloom issuer"
            )
        service = LabwareService(
            session,
            tenant_id=principal.tenant_id,
            email=principal.actor_subject,
            domain_code=domain_code,
            owner_repo_name=owner_repo_name,
        )
        return LabwareProjection(service).graph(**specification)

    return {
        CONTRACT: QueryExecutor(LabwareQueryDefinition, LabwareQueryParameters, execute)
    }


def manifest_delimited(payload, delimiter=","):
    output = io.StringIO()
    fields = [
        "pool_euid",
        "platform",
        "library_euid",
        "library_name",
        "specimen_euids",
        "controls",
        "library_location",
        "index_reagent_euid",
        "index_location",
        "sequencing_index",
        "qc_releases",
        "runs",
        "supporting_edge_euids",
        "complete",
        "issues",
    ]
    writer = csv.DictWriter(output, fieldnames=fields, delimiter=delimiter)
    writer.writeheader()
    for library in payload["libraries"]:
        evidence = (
            library["pool_path_edge_euids"]
            + library["index_edge_euids"]
            + library["holding_edge_euids"]
        )
        evidence += [
            e for specimen in library["specimens"] for e in specimen["edge_euids"]
        ]
        for location in (library["library_location"], library["index_location"]):
            if location:
                evidence.append(location["membership_edge_euid"])
        evidence += payload["pool_holding_edge_euids"]
        evidence += [r["edge_euid"] for r in library["qc_releases"]]

        def includes_library(run):
            membership = run.get("membership_evidence", {})
            groups = membership.get("draws", []) + membership.get("records", [])
            return any(
                m["library_euid"] == library["library_euid"]
                for group in groups
                for m in group["members"]
            )

        historical_runs = [run for run in payload["runs"] if includes_library(run)]
        for run in historical_runs:
            evidence += [
                value
                for key, value in run.items()
                if key.endswith("_edge_euid") and value
            ]
            for example in run["catalog_examples"]:
                evidence += example["association_edge_euids"] + [
                    example["reference"]["lineage_euid"]
                ]
        row = {
            "pool_euid": payload["pool_euid"],
            "platform": library["platform"],
            "library_euid": library["library_euid"],
            "library_name": library["library_name"],
            "specimen_euids": [
                s["specimen_euid"] for s in library["specimens"] if s["specimen_euid"]
            ],
            "controls": [
                s for s in library["specimens"] if s.get("control_material_euid")
            ],
            "library_location": library["library_location"],
            "index_reagent_euid": library["index_reagent_euid"],
            "index_location": library["index_location"],
            "sequencing_index": library["sequencing_index"],
            "qc_releases": library["qc_releases"],
            "runs": historical_runs,
            "supporting_edge_euids": sorted(set(evidence)),
            "complete": payload["complete"],
            "issues": payload["issues"],
        }
        writer.writerow(
            {
                k: json.dumps(v, separators=(",", ":"))
                if isinstance(v, (list, dict))
                else v
                for k, v in row.items()
            }
        )
    return output.getvalue()
