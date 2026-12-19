"""Bloom labware semantics over native TapDB factories, lineage and history.

The caller supplies an attributed, authorized native session. This service owns
no connection, alternate ORM, allocation table, workflow engine or implicit scope.
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from uuid import UUID

from daylily_tapdb.euid import binding_spec_version
from daylily_tapdb.external_references import (
    ExternalIdentifierTarget,
    ExternalLinkSpec,
    ExternalReferenceService,
    TapDBObjectTarget,
)
from daylily_tapdb.factory import IdentityClaimOutcome, IdentityScope, InstanceFactory
from daylily_tapdb.models.instance import content_instance, generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.revisions import RevisionConflict, apply_guarded_fields, lock_records
from daylily_tapdb.services.object_operations import (
    ObjectSelector,
    get_object,
    object_payload,
    resolve_object,
    update_object,
)
from daylily_tapdb.templates.manager import TemplateManager
from sqlalchemy import and_, or_, select

from bloom_lims.domain.labware_catalog import (
    COLLECTION_CONTENTS,
    CONTRACT,
    GENERIC_TUBE,
    MAWI_TUBE,
    RECEIPT_TEMPLATE,
    SPECIMEN_TEMPLATES,
)
from bloom_lims.domain.sequencing_indexes import effective_index
from bloom_lims.reference_preconditions import reference_preconditions

HOLD = "HOLDS_MATERIAL"
PLACEMENT = "rack_placement"
STORAGE_PLACEMENT = "storage_placement"
PLACEMENTS = {PLACEMENT, STORAGE_PLACEMENT}
DERIVED = "DERIVED_FROM"
FIXED_MEMBERSHIP = "contains"
WORKSET_MEMBERSHIP = "member_of"
OPERATION_OUTPUT = "operation_output"
VERSIONED_XRF_TEMPLATE = "reference/external_identifier/tapdb_object/3.0/"
OWY_ASSERTION = "bloom.owy/v1"
REFERENCE_ASSERTION = "bloom.labware.reference-assertion/v2"
DNA_QUANT_TEMPLATE = "data/qc/dna-quantification/2.1"
SOURCE_PRESERVATION = "requires_source_tube_preservation"
DESTRUCTION_STATES = frozenset({"destroyed", "disposed", "discarded"})


def properties(obj):
    return (obj.json_addl or {}).get("properties", {})


def reference_provenance(receipt, evidence=None):
    # The full command, user-supplied evidence and outcome are already on the
    # immutable receipt. DAG v2 limits edge provenance to 512 characters.
    data = {
        "format": REFERENCE_ASSERTION,
        "labware": {
            "contract": CONTRACT,
            "operation_receipt_euid": receipt.euid,
            "state": "active",
        },
    }
    # File revision pins are consumed directly from the assertion. Long command
    # evidence stays on the linked receipt with no lossy string truncation.
    if evidence is not None:
        inline = json.dumps(
            {**data, "source_evidence": evidence}, separators=(",", ":")
        )
        if len(inline) <= 512:
            return inline
    return json.dumps(data, separators=(",", ":"))


def labware_edge(edge):
    props = properties(edge)
    if "assertion_provenance" in props:
        raw = props["assertion_provenance"]
        try:
            assertion = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        if (
            isinstance(assertion, dict)
            and assertion.get("format") == REFERENCE_ASSERTION
        ):
            return assertion["labware"]
    return props.get("labware", {})


def identity(obj):
    return {
        "euid": obj.euid,
        "euid_spec_version": binding_spec_version(obj.euid_spec_version),
        "name": obj.name,
        "record_revision": obj.record_revision,
        "template_code": f"{obj.category}/{obj.type}/{obj.subtype}/{obj.version}",
        "category": obj.category,
        "type": obj.type,
        "subtype": obj.subtype,
        "version": obj.version,
        "tenant_id": str(obj.tenant_id) if obj.tenant_id is not None else None,
        "bstatus": obj.bstatus,
    }


def normalize_position(*, row, column):
    if not isinstance(row, str) or len(row.strip()) != 1 or not row.strip().isalpha():
        raise ValueError("row must be an alphabetic row label")
    if isinstance(column, bool) or not str(column).isdigit() or int(column) < 1:
        raise ValueError("column must be a positive, 1-based number or numeric string")
    return {"row": row.strip().upper(), "column": f"{int(column):02d}"}


def _merge_properties(original, updates):
    result = deepcopy(original) if isinstance(original, dict) else {}
    for key, value in updates.items():
        if value is None:
            raise ValueError(
                "Use clear_paths for explicit clearing; omitted fields remain unchanged"
            )
        result[key] = (
            _merge_properties(result.get(key, {}), value)
            if isinstance(value, dict)
            else deepcopy(value)
        )
    return result


class LabwareService:
    manages_receiving_plates = False
    supported_operations = {
        "create_object",
        "create_material",
        "create_collection_tube",
        "transfer",
        "place",
        "associate_index",
        "attach_qc",
        "register_run",
        "edit_properties",
        "workset_members",
        "attach_reference",
        "change_tube_scan",
        "attach_identifier_reference",
        "store_container",
        "record_pool_scope",
        "record_quant_decision",
        "resolve_source_preservation",
    }

    def __init__(
        self,
        session,
        *,
        tenant_id: UUID,
        email: str,
        domain_code: str,
        owner_repo_name: str,
    ):
        if not isinstance(tenant_id, UUID):
            raise ValueError("An explicit native tenant UUID is required")
        if not email or not domain_code or not owner_repo_name:
            raise ValueError("Actor, domain_code and owner_repo_name are required")
        self.session, self.tenant_id, self.email = session, tenant_id, email
        self.domain_code, self.owner_repo_name = domain_code, owner_repo_name
        self.templates = TemplateManager()
        self.factory = InstanceFactory(self.templates, domain_code=domain_code)
        self.operation_id = None
        self.operation = None
        self.receipt = None
        self.workset = None
        self.created_edges = []
        self.created_objects = []
        self._receiving_inputs = set()

    def _scope(self, model):
        return (
            model.tenant_id == self.tenant_id,
            model.domain_code == self.domain_code,
            model.issuer_app_code == self.owner_repo_name,
        )

    def _require(self, euid):
        obj, _ = resolve_object(
            self.session, ObjectSelector(euid=euid, record_type="instance")
        )
        if obj.is_deleted:
            raise LookupError(f"Object is retired: {euid}")
        if (obj.tenant_id, obj.domain_code, obj.issuer_app_code) != (
            self.tenant_id,
            self.domain_code,
            self.owner_repo_name,
        ):
            raise PermissionError(
                "Object is outside the requested Bloom tenant and deployment"
            )
        self._eligible_receiving_input(obj)
        return obj

    def _eligible_receiving_input(self, obj):
        if (
            self.receipt is not None
            and (obj.category, obj.type) == ("container", "tube")
            and obj.uid not in self._receiving_inputs
            and properties(self.receipt)["command"]["method"]
            not in {
                "receiving_tube_disposition",
                "record_destruction_decision",
                "attach_identifier_reference",
                "attach_reference",
                "change_tube_scan",
                "resolve_source_preservation",
            }
        ):
            from bloom_lims.domain.bench_disposition import receiving_hold

            # Contend with a concurrent hold, including the first hold on this tube.
            lock_records(self.session, [obj])
            if properties(obj).get("receiving_tube_disposition_revision") and (
                receiving_hold(self, obj) is not None
            ):
                raise RevisionConflict(
                    "The tube is on receiving hold. Release its hold first."
                )
            self._receiving_inputs.add(obj.uid)
        state = properties(obj).get("atlas_plate_disposition")
        if self.receipt is None or self.manages_receiving_plates or state is None:
            return
        if state != "accepted":
            raise RevisionConflict(
                "This receiving plate or its contents are unavailable for laboratory operations"
            )
        # Serialize an operation on accepted stock with an admission failure
        # that compensates an unsuccessful Atlas commit.
        if obj.uid not in self._receiving_inputs:
            lock_records(self.session, [obj])
            self._receiving_inputs.add(obj.uid)

    def object(self, euid):
        obj, kind = resolve_object(self.session, ObjectSelector(euid=euid))
        if kind != "template":
            if (obj.tenant_id, obj.domain_code, obj.issuer_app_code) != (
                self.tenant_id,
                self.domain_code,
                self.owner_repo_name,
            ):
                from daylily_tapdb.external_references import (
                    OPAQUE_IDENTIFIER_TEMPLATE_CODE,
                    TAPDB_OBJECT_TEMPLATE_CODE,
                )

                canonical = {
                    OPAQUE_IDENTIFIER_TEMPLATE_CODE.strip("/"),
                    TAPDB_OBJECT_TEMPLATE_CODE.strip("/"),
                    VERSIONED_XRF_TEMPLATE.strip("/"),
                }
                if (
                    kind != "instance"
                    or obj.tenant_id is not None
                    or identity(obj)["template_code"] not in canonical
                ):
                    raise PermissionError(
                        "Object is outside the requested Bloom tenant and deployment"
                    )
                incoming = self.session.scalar(
                    select(generic_instance_lineage.uid)
                    .join(
                        generic_instance,
                        generic_instance.uid
                        == generic_instance_lineage.parent_instance_uid,
                    )
                    .where(
                        *self._scope(generic_instance_lineage),
                        *self._scope(generic_instance),
                        generic_instance_lineage.child_instance_uid == obj.uid,
                        generic_instance_lineage.is_deleted.is_(False),
                        generic_instance.is_deleted.is_(False),
                    )
                    .limit(1)
                )
                if incoming is None:
                    raise PermissionError(
                        "External reference has no authorized tenant assertion"
                    )
        elif (
            obj.domain_code != self.domain_code
            or obj.issuer_app_code != self.owner_repo_name
        ):
            raise PermissionError("Template is outside this deployment")
        payload = get_object(self.session, ObjectSelector(euid=euid, record_type=kind))
        if kind == "instance" and (obj.category, obj.type) == (
            "data",
            "sequencing-run",
        ):
            from bloom_lims.domain.sequence_transfers import available_prefix_revisions

            payload["available_prefix_revisions"] = available_prefix_revisions(
                self, obj
            )
        if kind == "lineage":
            payload.update(
                parent_euid=obj.parent_instance.euid, child_euid=obj.child_instance.euid
            )
        return payload

    def template(self, template_code):
        parts = template_code.strip("/").split("/")
        if len(parts) != 4 or any(not part or "*" in part for part in parts):
            raise ValueError("Supply exact category/type/subtype/version coordinates")
        template = self.templates.get_template(
            self.session, "/".join(parts), domain_code=self.domain_code
        )
        if template is None:
            raise LookupError(f"Template not found: {template_code}")
        if template.issuer_app_code != self.owner_repo_name:
            raise PermissionError("Template belongs to another issuance owner")
        return template

    def instances(self, template_code):
        template = self.template(template_code)
        return self.session.scalars(
            select(generic_instance)
            .where(
                *self._scope(generic_instance),
                generic_instance.template_uid == template.uid,
                generic_instance.is_deleted.is_(False),
            )
            .order_by(generic_instance.euid)
        ).all()

    def _lineages_from_parent(
        self, parent, relationship_type=None, *, include_deleted=False
    ):
        conditions = [
            *self._scope(generic_instance_lineage),
            generic_instance_lineage.parent_instance_uid == parent.uid,
        ]
        if not include_deleted:
            conditions.append(generic_instance_lineage.is_deleted.is_(False))
        if relationship_type:
            conditions.append(
                generic_instance_lineage.relationship_type == relationship_type
            )
        return self.session.scalars(
            select(generic_instance_lineage)
            .where(*conditions)
            .order_by(generic_instance_lineage.euid)
        ).all()

    def _lineages_to_child(self, child, relationship_type=None):
        conditions = [
            *self._scope(generic_instance_lineage),
            generic_instance_lineage.child_instance_uid == child.uid,
            generic_instance_lineage.is_deleted.is_(False),
        ]
        if relationship_type:
            conditions.append(
                generic_instance_lineage.relationship_type == relationship_type
            )
        return self.session.scalars(
            select(generic_instance_lineage)
            .where(*conditions)
            .order_by(generic_instance_lineage.euid)
        ).all()

    def execute(self, method, request, *, operation_key, operation, workset_euid=None):
        """Claim the native command identity and commit its entire result atomically."""
        if not operation_key or len(operation_key) > 450:
            raise ValueError("operation_key must contain 1–450 characters")
        if not self.session.in_transaction():
            self.session.begin()
        evidence = {
            "method": method,
            "request": request,
            "operation": operation,
            "workset_euid": workset_euid,
        }
        claim = self.factory.claim_instance_by_identity(
            self.session,
            template_code=RECEIPT_TEMPLATE,
            identity_key=f"bloom.labware/v2:{operation_key}",
            name=operation,
            scope=IdentityScope.TENANT,
            tenant_id=self.tenant_id,
            properties={
                "operation_id": operation_key,
                "command": evidence,
                "state": "in_progress",
            },
            command_evidence=evidence,
            create_children=False,
        )
        self.receipt = claim.instance
        if claim.outcome == IdentityClaimOutcome.EXISTING:
            if properties(self.receipt).get("command") != evidence:
                raise RevisionConflict(
                    "operation_key already belongs to a different command"
                )
            result = properties(self.receipt).get("result")
            if properties(self.receipt).get("state") != "complete" or result is None:
                raise RevisionConflict(
                    "Operation has no completed native receipt; reconcile its recorded state"
                )
            self.session.commit()
            return {**deepcopy(result), "replayed": True}
        self.operation_id, self.operation = operation_key, operation
        self._receiving_inputs.clear()
        self.created_edges, self.created_objects = [], []
        self.workset = self._require(workset_euid) if workset_euid else None
        if self.workset is not None and (self.workset.category, self.workset.type) != (
            "subject",
            "workset",
        ):
            raise ValueError("workset_euid must identify a workset")
        if method not in self.supported_operations:
            raise ValueError("Unknown labware operation")
        result = getattr(self, method)(request)
        for obj in self.created_objects:
            self._edge(self.receipt, obj, OPERATION_OUTPUT)
        result = {
            **result,
            "operation_id": self.operation_id,
            "operation_receipt_euid": self.receipt.euid,
            "operation_receipt_euid_spec_version": binding_spec_version(
                self.receipt.euid_spec_version
            ),
            "edge_euids": [edge.euid for edge in self.created_edges],
            "replayed": False,
            "tenant_id": str(self.tenant_id),
            "owner_service": "bloom",
        }
        payload = deepcopy(self.receipt.json_addl)
        payload["properties"].update(state="complete", result=result)
        apply_guarded_fields(
            self.session,
            self.receipt,
            {"json_addl": payload},
            expected_revision=self.receipt.record_revision,
        )
        self.session.commit()
        return result

    def _decorate(self, edge, **details):
        if self.receipt is None:
            raise RuntimeError(
                "Persisted labware actions require a native operation receipt"
            )
        payload = deepcopy(edge.json_addl or {})
        payload.setdefault("properties", {})["labware"] = {
            "contract": CONTRACT,
            "operation_id": self.operation_id,
            "operation_receipt_euid": self.receipt.euid,
            "operation": self.operation,
            "state": "active",
            **details,
        }
        apply_guarded_fields(
            self.session,
            edge,
            {"json_addl": payload},
            expected_revision=edge.record_revision,
        )
        self.created_edges.append(edge)

    def _edge(self, parent, child, relation, **details):
        self._eligible_receiving_input(parent)
        self._eligible_receiving_input(child)
        edge = self.factory.link_instances(self.session, parent, child, relation)
        self._decorate(edge, **details)
        return edge

    def _link_once(self, parent, child, relation):
        existing = [
            edge
            for edge in self._lineages_to_child(child, relation)
            if edge.parent_instance_uid == parent.uid
        ]
        return existing[0] if existing else self._edge(parent, child, relation)

    @staticmethod
    def _check_template_properties(template, props):
        if properties(template).get(
            "labware_contract"
        ) != CONTRACT or template.category not in {
            "container",
            "material",
            "data",
            "subject",
            "equipment",
        }:
            raise ValueError(
                "The exact template must declare the current Bloom labware contract"
            )
        if {
            "geometry",
            "position",
            "capacity",
            "labware_contract",
            "atlas_plate_disposition",
            "receiving_tube_disposition_revision",
            "ordered_disposition_revision",
            "bench_disposition_decision_revision",
            "inventory_quantity_revision",
            "bench_storage_designation",
        } & props.keys():
            raise ValueError(
                "Geometry, fixed positions and capacity are defined by the template"
            )
        declared_platform = properties(template).get("platform")
        if "platform" in props and props["platform"] != declared_platform:
            raise ValueError("Platform is defined by the typed template")

    def _make(self, template_code, name, props=None, *, identity_key=None):
        template = self.template(template_code)
        props = deepcopy(props or {})
        self._check_template_properties(template, props)
        if identity_key is None:
            obj = self.factory.create_instance(
                self.session,
                template_code,
                name,
                properties=props,
                tenant_id=self.tenant_id,
                create_children=True,
            )
        else:
            claim = self.factory.claim_instance_by_identity(
                self.session,
                template_code=template_code,
                name=name,
                identity_key=identity_key,
                scope=IdentityScope.TENANT,
                tenant_id=self.tenant_id,
                properties=props,
                create_children=True,
            )
            if claim.outcome == IdentityClaimOutcome.EXISTING:
                raise ValueError(
                    "This issuer-qualified stock plate barcode is already in use"
                )
            obj = claim.instance
        self.created_objects.append(obj)
        if self.workset is not None:
            self._edge(self.workset, obj, WORKSET_MEMBERSHIP)
        if obj.type in {"plate", "rack"}:
            for edge in self._lineages_from_parent(obj, FIXED_MEMBERSHIP):
                self._decorate(edge)
        return obj

    def _holder(self, euid):
        obj = self._require(euid)
        if obj.category != "container" or obj.type not in {
            "tube",
            "well",
            "flowcell",
            "bottle",
        }:
            raise ValueError(
                "A material holder must be a tube, plate well, bottle or flowcell"
            )
        return obj

    def _location(self, source):
        held = self._lineages_to_child(source, HOLD)
        if len(held) != 1:
            raise ValueError("Source must have one native material holder")
        edge = held[0]
        holder = self._holder(edge.parent_instance.euid)
        return self._holder_location(holder, edge.euid)

    def _holder_location(self, holder, placement_lineage_euid):
        site = {
            "holder_euid": holder.euid,
            "holder_type": holder.type,
            "placement_lineage_euid": placement_lineage_euid,
            "position_lineage_euid": None,
            "container_euid": None,
            "rack_euid": None,
            "plate_euid": None,
            "slot_euid": None,
            "well_euid": None,
            "position": None,
        }
        if holder.type == "well":
            membership = self._lineages_to_child(holder, FIXED_MEMBERSHIP)
            if len(membership) != 1:
                raise ValueError("Fixed well lacks a unique parent plate")
            site.update(
                plate_euid=membership[0].parent_instance.euid,
                container_euid=membership[0].parent_instance.euid,
                position_lineage_euid=membership[0].euid,
                well_euid=holder.euid,
                position=properties(holder).get("position"),
            )
        elif holder.type == "tube":
            placements = self._active_placements(holder)
            if len(placements) > 1:
                raise ValueError("Source tube has multiple current positions")
            if placements:
                placement = placements[0]
                parent = placement.parent_instance
                site.update(
                    position_lineage_euid=placement.euid, container_euid=parent.euid
                )
                if parent.type == "rack-slot":
                    membership = self._lineages_to_child(parent, FIXED_MEMBERSHIP)
                    if len(membership) != 1:
                        raise ValueError("Rack slot lacks a unique rack")
                    site.update(
                        rack_euid=membership[0].parent_instance.euid,
                        container_euid=membership[0].parent_instance.euid,
                        slot_euid=parent.euid,
                        position=properties(parent).get("position"),
                    )
        return site

    @staticmethod
    def _location_token(location):
        return {
            k: location[k]
            for k in ("holder_euid", "placement_lineage_euid", "position_lineage_euid")
        }

    def _content(self, holder):
        edges = self._lineages_from_parent(holder, HOLD)
        if len(edges) != 1:
            raise ValueError(f"{holder.euid} must hold exactly one material portion")
        return self._require(edges[0].child_instance.euid)

    def _empty(self, holder):
        if self._lineages_from_parent(holder, HOLD):
            raise ValueError(
                f"Destination {holder.euid} already owns a material portion"
            )

    def _own(self, holder, material):
        if (
            not isinstance(material, content_instance)
            or material.category != "material"
        ):
            raise ValueError(
                "Material template must instantiate a native material portion"
            )
        if self._lineages_to_child(material, HOLD):
            raise ValueError(
                "A material portion already has its lifetime owning holder"
            )
        holder_code = identity(holder)["template_code"]
        accepted = COLLECTION_CONTENTS.get(holder_code)
        is_mawi = holder.subtype == MAWI_TUBE.split("/")[2]
        if is_mawi and (material.type, material.subtype) != ("specimen", "buccal"):
            raise ValueError("The Mawi collection tube accepts buccal material")
        if (
            not is_mawi
            and accepted is not None
            and holder_code != GENERIC_TUBE
            and identity(material)["template_code"]
            not in {SPECIMEN_TEMPLATES[k] for k in accepted}
        ):
            raise ValueError(
                "This collection tube does not support the selected material type"
            )
        # A genuine state change on the holder serializes concurrent fills under
        # repeatable read, including a pool compose racing an ordinary fill.
        data = deepcopy(holder.json_addl or {})
        props = data.setdefault("properties", {})
        props["material_occupancy_revision"] = (
            props.get("material_occupancy_revision", 0) + 1
        )
        apply_guarded_fields(
            self.session,
            holder,
            {"json_addl": data},
            expected_revision=holder.record_revision,
        )
        return self._edge(holder, material, HOLD)

    def position_object(self, parent_euid, *, row=None, column=None):
        parent = self._require(parent_euid)
        if parent.category != "container" or parent.type not in {"plate", "rack"}:
            raise ValueError("Position lookup requires a plate or rack")
        geometry = properties(parent).get("geometry")
        if geometry is None:
            if parent.subtype != "unassigned-rack":
                raise ValueError("Labware geometry is unavailable")
            if row is not None or column is not None:
                raise ValueError("An unassigned rack has no row or column")
            expected = None
        else:
            expected = normalize_position(row=row, column=column)
            if (
                expected["row"] not in geometry["row_labels"]
                or expected["column"] not in geometry["column_labels"]
            ):
                raise ValueError("Position is outside the recorded labware geometry")
        matches = [
            edge.child_instance
            for edge in self._lineages_from_parent(parent, FIXED_MEMBERSHIP)
            if properties(edge.child_instance).get("position") == expected
        ]
        if len(matches) != 1:
            raise LookupError(
                "The permanent position is missing or ambiguous; reads never create positions"
            )
        return self._require(matches[0].euid)

    def _plate_wells(self, plate):
        return {
            properties(edge.child_instance)["position"]["row"]
            + properties(edge.child_instance)["position"]["column"]: edge.child_instance
            for edge in self._lineages_from_parent(plate, FIXED_MEMBERSHIP)
            if edge.child_instance.type == "well"
        }

    def occupants(self, euid):
        holder = self._require(euid)
        if holder.type == "rack-slot":
            relation = PLACEMENT
        elif (
            holder.type in {"tube", "well", "flowcell", "bottle"}
            and holder.category == "container"
        ):
            relation = HOLD
        elif holder.category == "container" and holder.type in {"box", "freezer"}:
            relation = STORAGE_PLACEMENT
        else:
            raise ValueError(
                "Occupancy lookup requires a holder or permanent rack slot"
            )
        result = []
        for edge in self._lineages_from_parent(holder, relation):
            if relation != HOLD and labware_edge(edge).get("state") != "active":
                continue
            child = self._require(edge.child_instance.euid)
            result.append(
                {
                    "object": identity(child),
                    "edge_euid": edge.euid,
                    "edge_revision": edge.record_revision,
                }
            )
        return result

    @staticmethod
    def _check_object_template(template):
        if template.category == "material" or template.type in {
            "well",
            "rack-slot",
            "operation",
            "qc",
            "sequencing-run",
            "seq-data-xfer",
            "bench-work",
        }:
            raise ValueError(
                "Use the holder-fill, QC or run operation; fixed positions are created with their parent"
            )

    def preview_object(self, request):
        template = self.template(request.template_code)
        self._check_object_template(template)
        self._check_template_properties(template, request.properties)
        if request.workset_euid:
            group = self._require(request.workset_euid)
            if (group.category, group.type) != ("subject", "workset"):
                raise ValueError("workset_euid must identify a workset")
        children = [
            child
            for layout in template.json_addl.get("instantiation_layouts", [])
            if layout["relationship_type"] == FIXED_MEMBERSHIP
            for child in layout["child_templates"]
        ]
        addresses = [
            position
            for child in children
            if (
                position := child.get("json_addl", {})
                .get("properties", {})
                .get("position")
            )
        ]
        return {
            "template_code": request.template_code,
            "name": request.name,
            "geometry": properties(template).get("geometry"),
            "positions": len(children),
            "addresses": addresses,
        }

    def create_object(self, request):
        self._check_object_template(self.template(request["template_code"]))
        obj = self._make(
            request["template_code"], request["name"], request.get("properties")
        )
        result = {"object": identity(obj)}
        if obj.type in {"plate", "rack"}:
            result["positions"] = [
                {
                    "object": identity(edge.child_instance),
                    "position": properties(edge.child_instance).get("position"),
                    "membership_edge_euid": edge.euid,
                }
                for edge in self._lineages_from_parent(obj, FIXED_MEMBERSHIP)
            ]
        return result

    def create_material(self, request):
        from bloom_lims.domain.library_pool import is_sequencing_pool

        holder = self._holder(request["holder_euid"])
        if is_sequencing_pool(self.template(request["template_code"])):
            raise ValueError(
                "A sequencing library pool requires qualified member contributions"
            )
        lock_records(self.session, [holder])
        self._empty(holder)
        material = self._make(
            request["template_code"], request["name"], request.get("properties")
        )
        self._own(holder, material)
        for reference in request.get("references", []):
            self.attach_reference({**reference, "source_euid": material.euid})
        return {"holder": identity(holder), "material": identity(material)}

    def create_collection_tube(self, request):
        template_code = request["tube_template_code"]
        if template_code not in COLLECTION_CONTENTS:
            raise ValueError("Select a supported collection tube type")
        content = request.get("content")
        if content is not None and content not in COLLECTION_CONTENTS[template_code]:
            raise ValueError("The selected tube does not support this material type")
        props = deepcopy(request.get("properties", {}))
        props["tube_written_details"] = deepcopy(
            request.get("tube_written_details", {})
        )
        tube = self._make(template_code, request["name"], props)
        result = {"tube": identity(tube), "material": None}
        if content is not None:
            portion = self._make(
                SPECIMEN_TEMPLATES[content],
                request["name"] + " " + content,
                request.get("material_properties"),
            )
            self._own(tube, portion)
            result["material"] = identity(portion)
        for reference in request.get("references", []):
            self.attach_reference({**reference, "source_euid": tube.euid})
        for identifier in request.get("identifiers", []):
            target = ExternalIdentifierTarget(
                namespace=identifier["namespace"],
                kind=identifier["kind"],
                value=identifier["value"],
                scope="tenant",
                tenant_id=self.tenant_id,
            )
            outcome = ExternalReferenceService(self.session).attach(
                tube,
                ExternalLinkSpec(
                    target=target,
                    relationship_type="physical_identifier",
                    assertion_authority="bloom.collection-tube/v2",
                    asserted_at=datetime.now(timezone.utc),
                    assertion_provenance=self.operation_id,
                ),
                **reference_preconditions(
                    self.session, tube, target, "physical_identifier"
                ),
            )
            self.created_edges.append(outcome.lineage)
        return result

    def transfer(self, request):
        sources = [self._holder(euid) for euid in request["source_holder_euids"]]
        destination = self._holder(request["destination_holder_euid"])
        if (
            not sources
            or len({obj.euid for obj in sources}) != len(sources)
            or destination.euid in {obj.euid for obj in sources}
        ):
            raise ValueError(
                "Transfers require distinct source and destination holders"
            )
        lock_records(self.session, [destination, *sources])
        self._empty(destination)
        inputs = [self._content(source) for source in sources]
        from bloom_lims.domain.library_pool import (
            is_sequencing_pool,
            reject_issues,
            selection,
        )

        target_template = self.template(request["material_template_code"])
        acceptance = {}
        if is_sequencing_pool(target_template):
            if request["kind"] != "pooling":
                raise ValueError(
                    "Use physical pooling for a new library pool or record a withdrawal through pool draws"
                )
            from bloom_lims.domain.pool_policy import admission

            selection_data = {
                "platform": properties(target_template)["platform"],
                "name": request["name"],
                "source_well_euids": request["source_holder_euids"],
                "destination_tube_euid": destination.euid,
                "proposal_euid": request.get("proposal_euid"),
                "decision_receipt_euid": request.get("decision_receipt_euid"),
            }
            if request.get("pilot_workset_euid"):
                selection_data.update(
                    work_scope=request["work_scope"],
                    pilot_workset_euid=request["pilot_workset_euid"],
                )
            facts, _, _, holders, _ = selection(self, selection_data, writing=True)
            reject_issues(facts)
            acceptance = admission(self, selection_data, facts, holders)
        from bloom_lims.domain.bench_allocation import authorize_transfer

        authorize_transfer(
            self,
            inputs,
            request.get("bench_item_euid"),
            bench_claim_euid=request.get("bench_claim_euid"),
            transfer_kind=request["kind"],
        )
        releases = [self.transfer_release(material) for material in inputs]
        material = self._make(
            request["material_template_code"],
            request["name"],
            request.get("properties"),
        )
        if acceptance and request.get("pilot_workset_euid"):
            from bloom_lims.domain.forecast_scope import POOL_WORKSET

            self._edge(self.workset, material, POOL_WORKSET)
        if request["kind"] == "pooling":
            if material.type != "pool":
                raise ValueError("Pooling requires a typed pool output")
            if not acceptance and material.subtype in {"ilmn-library", "ont-library"}:
                if any(item.type != "library" for item in inputs):
                    raise ValueError("A library pool requires library inputs")
            elif not acceptance:
                allowed = properties(
                    self.template(request["material_template_code"])
                ).get("pool_input_templates")
                if not allowed or any(
                    identity(item)["template_code"] not in allowed for item in inputs
                ):
                    raise ValueError(
                        "Pool inputs must match the output template's declared input templates"
                    )
        platforms = {
            properties(item).get("platform") for item in [material, *inputs]
        } - {None}
        if len(platforms) > 1:
            raise ValueError("A transfer cannot combine sequencing platforms")
        self._own(destination, material)
        for source, portion in zip(sources, inputs):
            self._edge(portion, material, DERIVED)
            self._edge(source, destination, request["kind"] + "_source_container")
        if request.get("reextracts_failed_quant_euid"):
            if request["kind"] != "extraction" or (material.type, material.subtype) != (
                "sample",
                "gdna",
            ):
                raise ValueError("A re-extraction must produce a new gDNA portion")
            failed = self._require(request["reextracts_failed_quant_euid"])
            if (
                identity(failed)["template_code"] != DNA_QUANT_TEMPLATE
                or properties(failed).get("measurement", {}).get("outcome") != "fail"
            ):
                raise ValueError(
                    "Select the specific failed DNA quantification for re-extraction"
                )
            measured = self._lineages_to_child(failed, "measurement_of_material")
            if len(measured) != 1:
                raise ValueError(
                    "The failed quant must identify its original gDNA material"
                )
            protected, failed_unknown = self._original_source_tubes(
                measured[0].parent_instance
            )
            source_tubes, unresolved = self._original_source_tubes(material)
            if (
                failed_unknown
                or unresolved
                or not protected
                or set(source_tubes) != set(protected)
            ):
                raise ValueError(
                    "Re-extraction inputs must trace to the original tubes protected by this failure"
                )
            self._edge(failed, material, "reextraction_for_failed_quant")
        for release in releases:
            if release is not None:
                self._edge(release, material, "released_by_qc")
        if acceptance:
            self._edge(self.receipt, material, "contributes_to_pool")
            acceptance.update(
                pool_euid=material.euid,
                pool_revision=material.record_revision,
                destination_tube_euid=destination.euid,
                members=facts["members"],
            )
        from bloom_lims.domain import bench_inventory

        bench_inventory.native_transfer(self, inputs, material, request)
        if (
            request.get("bench_item_euid")
            and request["kind"] == "transfer"
            and len(inputs) == 1
            and destination.type == "tube"
        ):
            from bloom_lims.domain.bench_sources import record_tube_exit

            item = self._require(request["bench_item_euid"])
            if any(
                e.parent_instance.type == "rack-slot"
                for e in self._active_placements(destination)
            ):
                record_tube_exit(self, item, inputs[0], sources[0], destination)
        return {
            "holder": identity(destination),
            "material": identity(material),
            "source_material_euids": [item.euid for item in inputs],
            **acceptance,
        }

    @staticmethod
    def _require_movable(obj):
        if (
            obj.type == "tube"
            and (obj.bstatus or "").strip().lower() in DESTRUCTION_STATES
        ):
            raise ValueError("A disposed tube cannot be moved")

    def place(self, request):
        tube = self._holder(request["tube_euid"])
        if tube.type != "tube":
            raise ValueError("Rack placements move whole tubes")
        position = request.get("position")
        slot = self.position_object(
            request["rack_euid"],
            row=position["row"] if position else None,
            column=position["column"] if position else None,
        )
        lock_records(self.session, [tube, slot])
        self._require_movable(tube)
        old = self._active_placements(tube)
        if len(old) > 1:
            raise ValueError("Tube has multiple active placements")
        previous = old[0] if old else None
        if request["expected_current_placement_euid"] != (
            previous.euid if previous else None
        ):
            raise RevisionConflict(
                "The current tube placement differs from the supplied precondition"
            )
        if previous is not None and previous.parent_instance_uid == slot.uid:
            raise ValueError("Tube already occupies this slot")
        if properties(slot).get("capacity") == 1 and self.occupants(slot.euid):
            raise ValueError("Destination rack slot is occupied")
        edge = self._edge(
            slot, tube, PLACEMENT, position=properties(slot).get("position")
        )
        self._close_placement(previous, edge)
        self._record_holder_move(slot)
        if previous is not None and previous.parent_instance.type == "rack-slot":
            self._record_holder_move(previous.parent_instance)
        self._record_holder_move(tube)
        return {
            "tube": identity(tube),
            "slot": identity(slot),
            "rack": identity(self._require(request["rack_euid"])),
            "placement_euid": edge.euid,
            "previous_placement_euid": previous.euid if previous else None,
            "position": properties(slot).get("position"),
        }

    def _active_placements(self, obj):
        return [
            edge
            for edge in self._lineages_to_child(obj)
            if edge.relationship_type in PLACEMENTS
            and labware_edge(edge).get("state") == "active"
        ]

    def _record_holder_move(self, holder):
        # The source row must change when its placement changes, including its first
        # placement. This lets the native repeatable-read pick transaction detect a
        # concurrent move while locking the same physical holder.
        data = deepcopy(holder.json_addl or {})
        props = data.setdefault("properties", {})
        props["physical_location_revision"] = (
            props.get("physical_location_revision", 0) + 1
        )
        apply_guarded_fields(
            self.session,
            holder,
            {"json_addl": data},
            expected_revision=holder.record_revision,
        )

    def _close_placement(self, previous, replacement):
        if previous is None:
            return
        lock_records(self.session, [previous])
        payload = deepcopy(previous.json_addl)
        payload["properties"]["labware"].update(
            state="superseded",
            closed_by_operation_id=self.operation_id,
            closed_by_operation_receipt_euid=self.receipt.euid,
            closed_at=replacement.created_dt.isoformat(),
        )
        apply_guarded_fields(
            self.session,
            previous,
            {"json_addl": payload},
            expected_revision=previous.record_revision,
        )

    def store_container(self, request):
        obj, storage = (
            self._require(request["container_euid"]),
            self._require(request["storage_euid"]),
        )
        if obj.category != "container" or obj.type not in {
            "tube",
            "bottle",
            "rack",
            "plate",
            "box",
        }:
            raise ValueError(
                "Storage placement requires a movable tube, bottle, rack, plate or box"
            )
        if storage.category != "container" or storage.type not in {"box", "freezer"}:
            raise ValueError("Storage destination must be a typed box or freezer")
        lock_records(self.session, [obj, storage])
        self._require_movable(obj)
        old = self._active_placements(obj)
        if len(old) > 1:
            raise ValueError("Container has multiple active physical placements")
        previous = old[0] if old else None
        if request["expected_current_placement_euid"] != (
            previous.euid if previous else None
        ):
            raise RevisionConflict(
                "The current physical placement differs from the supplied precondition"
            )
        if previous is not None and previous.parent_instance_uid == storage.uid:
            raise ValueError("Container already occupies this storage object")
        pending, seen = [storage], set()
        while pending:
            parent = pending.pop()
            if parent.uid == obj.uid:
                raise ValueError(
                    "Storage placement would create a physical containment cycle"
                )
            if parent.uid in seen:
                continue
            seen.add(parent.uid)
            pending.extend(
                edge.parent_instance for edge in self._active_placements(parent)
            )
        edge = self._edge(storage, obj, STORAGE_PLACEMENT, position=None)
        self._close_placement(previous, edge)
        self._record_holder_move(obj)
        return {
            "container": identity(obj),
            "storage": identity(storage),
            "placement_euid": edge.euid,
            "previous_placement_euid": previous.euid if previous else None,
        }

    def associate_index(self, request):
        well, reagent_well = (
            self._holder(request["library_well_euid"]),
            self._holder(request["reagent_well_euid"]),
        )
        if (
            well.type != "well"
            or reagent_well.type != "well"
            or well.uid == reagent_well.uid
        ):
            raise ValueError("Index association requires two distinct fixed wells")
        lock_records(self.session, [well, reagent_well])
        library, reagent = self._content(well), self._content(reagent_well)
        lock_records(self.session, [library, reagent])
        if library.type != "library" or reagent.type != "reagent":
            raise ValueError(
                "Associate a library portion with an index/barcode reagent portion"
            )
        platform = properties(library).get("platform")
        if properties(reagent).get("platform") != platform:
            raise ValueError("Library and reagent platforms differ")
        index = properties(reagent).get("sequencing_index", {})
        from bloom_lims.domain.library_pool import plate_for, stock_definition

        reagent_plate = plate_for(self, reagent_well)
        library_plate = plate_for(self, well)
        stock_map = stock_definition(self, reagent_plate, reagent_well, index)
        from bloom_lims.domain.pool_policy import governs

        if (
            stock_map
            or governs(self, [library], request)
            or (isinstance(index, dict) and index.get("profile"))
        ):
            profile, _, _ = effective_index(platform, index)
        else:
            from bloom_lims.domain.sequencing_indexes import REAGENT_FIELDS

            fields = REAGENT_FIELDS.get(platform)
            if (
                not fields
                or not isinstance(index, dict)
                or any(not index.get(f) for f in fields)
            ):
                raise ValueError(
                    "The reagent needs its explicit sequencing index identifiers and sequences"
                )
            if platform == "ULTIMA" and (
                index.get("Index2_Barcode_Num") or index.get("Index2_Barcode_Sequence")
            ):
                raise ValueError(
                    "Secondary UG barcodes require their own approved profile"
                )
            profile = None
        if self._lineages_to_child(library, "indexed_with"):
            raise ValueError("Library already has an index association")
        binding = self._edge(
            reagent, library, "indexed_with", sequencing_index=index, profile=profile
        )
        from bloom_lims.domain.bench_allocation import update_state

        update_state(
            self,
            library,
            physical_index_assignment_revision=properties(library).get(
                "physical_index_assignment_revision", 0
            )
            + 1,
        )
        if stock_map:
            self._link_once(
                library, self._require(stock_map), "library_uses_registered_index_map"
            )
        self._edge(reagent_well, well, "index_source_well")
        self._link_once(self.receipt, reagent_plate, "actual_index_stock_plate")
        self._link_once(self.receipt, library_plate, "indexed_library_plate")
        from bloom_lims.domain.shared_stock import record_use

        shared_use = (
            record_use(self, reagent_plate, reagent_well, library)
            if stock_map
            else None
        )
        return {
            "library": identity(library),
            "reagent": identity(reagent),
            "shared_use": shared_use,
            "index_edge_euid": binding.euid,
            "stock_plate_euid": reagent_plate.euid,
            "stock_well_euid": reagent_well.euid,
            "library_plate_euid": library_plate.euid,
            "library_well_euid": well.euid,
            "map_euid": stock_map,
            "sequencing_index": index,
            "profile": profile,
            "operator": self.email,
            "recorded_at": self.receipt.created_dt.isoformat(),
        }

    def attach_qc(self, request):
        well = self._holder(request["well_euid"])
        if well.type != "well":
            raise ValueError("QC measurement requires a fixed well")
        return self._attach_holder_qc(
            well,
            self._content(well),
            request["template_code"],
            request["name"],
            request["measurement"],
        )

    def _attach_holder_qc(self, holder, material, template_code, name, measurement):
        lock_records(self.session, [holder, material])
        if not measurement.get("assay") or measurement.get("outcome") not in {
            "pass",
            "fail",
        }:
            raise ValueError("QC requires an explicit assay and pass/fail outcome")
        previous = [
            edge
            for edge in self._lineages_from_parent(material, "measurement_of_material")
            if properties(edge.child_instance).get("measurement", {}).get("assay")
            == measurement["assay"]
        ]
        if previous:
            raise ValueError(
                "This material already has a QC decision for this assay; use native correction history"
            )
        result = self._make(template_code, name, {"measurement": measurement})
        if (result.category, result.type) != ("data", "qc"):
            raise ValueError("QC requires a typed QC-result template")
        self._edge(
            holder,
            result,
            "measurement_of_tube" if holder.type == "tube" else "measurement_of_well",
        )
        self._edge(material, result, "measurement_of_material")
        outcome = {
            "result": identity(result),
            holder.type: identity(holder),
            "material": identity(material),
        }
        if (
            (material.type, material.subtype) == ("sample", "gdna")
            and identity(result)["template_code"] == DNA_QUANT_TEMPLATE
            and measurement["outcome"] == "fail"
        ):
            sources, unknown = self._original_source_tubes(material)
            if sources:
                lock_records(self.session, list(sources.values()))
            for tube in sources.values():
                self._edge(result, tube, SOURCE_PRESERVATION)
                self._advance_preservation_revision(tube)
            outcome["preserve_source_tube_euids"] = sorted(sources)
            outcome["unresolved_material_euids"] = sorted(unknown)
            outcome["previously_disposed_tube_euids"] = sorted(
                tube.euid
                for tube in sources.values()
                if (tube.bstatus or "").lower() in DESTRUCTION_STATES
            )
        return outcome

    def _original_source_tubes(self, material):
        tubes, unknown, visited = {}, set(), set()
        pending = [material]
        while pending:
            portion = pending.pop()
            if portion.uid in visited:
                continue
            visited.add(portion.uid)
            inputs = self._lineages_to_child(portion, DERIVED)
            if inputs:
                pending.extend(edge.parent_instance for edge in inputs)
            elif portion.type != "control":
                owners = self._lineages_to_child(portion, HOLD)
                if (
                    len(owners) == 1
                    and owners[0].parent_instance.type == "tube"
                    and (
                        portion.type == "specimen"
                        or (portion.type, portion.subtype) == ("sample", "gdna")
                    )
                ):
                    tube = owners[0].parent_instance
                    tubes[tube.euid] = tube
                else:
                    unknown.add(portion.euid)
        return tubes, unknown

    def _dewey_evidence(self, source, document, relation):
        target_tenant = document["target_tenant_id"]
        if target_tenant is not None and str(target_tenant) != str(self.tenant_id):
            raise PermissionError(
                "Pilot evidence cannot reference a record in a different Dewey tenant"
            )
        return self.attach_reference(
            {
                "source_euid": source.euid,
                "target_euid": document["target_euid"],
                "target_tenant_id": str(target_tenant)
                if target_tenant is not None
                else None,
                "service_id": "dewey",
                "target_euid_spec_version": document["target_euid_spec_version"],
                "object_kind": document["object_kind"],
                "relationship_type": relation,
                "assertion_authority": "bloom.labware/v2",
                "source_evidence": document["revision"],
            }
        )

    def record_quant_decision(self, request):
        if "tube_euid" in request:
            holder = self._holder(request["tube_euid"])
            if holder.type != "tube":
                raise ValueError("The quant row must identify a physical tube")
        else:
            plate = self._require(request["plate_euid"])
            if (plate.category, plate.type) != ("container", "plate"):
                raise ValueError("Quant rows must reference a fixed plate")
            holder = self.position_object(plate.euid, **request["position"])
            if holder.euid != request["well_euid"]:
                raise ValueError(
                    "The quant row must match the recorded plate, address and well"
                )
        material = self._content(holder)
        if material.euid != request["gdna_material_euid"] or (
            material.category,
            material.type,
            material.subtype,
        ) != ("material", "sample", "gdna"):
            raise ValueError(
                "The quant row must match the exact gDNA portion in its recorded holder"
            )
        measurement = {
            **request["measurement"],
            "rule_release": request["rule_release"],
            "decision_ref": request["decision_ref"],
            "row_key": request["row_key"],
        }
        outcome = self._attach_holder_qc(
            holder, material, DNA_QUANT_TEMPLATE, "gDNA quantification", measurement
        )
        result = self._require(outcome["result"]["euid"])
        if measurement["outcome"] == "fail" and outcome["unresolved_material_euids"]:
            # Record the failed measurement and every known source even when
            # another branch requires operator reconciliation.
            outcome["source_reconciliation_required"] = True
        outcome["quant_file"] = self._dewey_evidence(
            result, request["quant_file"], "quant_source_file"
        )
        return outcome

    def _source_preservation(self, tube):
        if (tube.category, tube.type) != ("container", "tube"):
            raise ValueError("Source preservation requires a physical tube")
        # Each resolution is a native operation receipt shared by one failed
        # decision and one tube. A passing sibling must not release other holds.
        cleared = set()
        for resolution in self._lineages_to_child(tube, "source_preservation_resolved"):
            receipt = resolution.parent_instance
            cleared.update(
                edge.parent_instance_uid
                for edge in self._lineages_to_child(receipt, "resolved_failed_quant")
            )
        pending = {
            edge.parent_instance_uid: {
                "failed_quant_euid": edge.parent_instance.euid,
                "edge_euid": edge.euid,
                "basis": SOURCE_PRESERVATION,
            }
            for edge in self._lineages_to_child(tube, SOURCE_PRESERVATION)
        }
        # Decisions recorded before the preservation relation existed remain
        # effective. Traverse only this original tube's typed material ancestry.
        roots = [edge.child_instance for edge in self._lineages_from_parent(tube, HOLD)]
        original = [
            m.uid
            for m in roots
            if (m.type == "specimen" or (m.type, m.subtype) == ("sample", "gdna"))
            and not self._lineages_to_child(m, DERIVED)
        ]
        if original:
            edge, material = generic_instance_lineage, generic_instance
            portions = (
                select(material.uid.label("uid"))
                .where(material.uid.in_(original))
                .cte(recursive=True)
            )
            portions = portions.union(
                select(edge.child_instance_uid)
                .join(portions, edge.parent_instance_uid == portions.c.uid)
                .where(
                    *self._scope(edge),
                    edge.relationship_type == DERIVED,
                    edge.is_deleted.is_(False),
                )
            )
            from sqlalchemy.orm import aliased

            result = aliased(generic_instance)
            historical = self.session.execute(
                select(edge, result)
                .select_from(edge)
                .join(portions, edge.parent_instance_uid == portions.c.uid)
                .join(material, material.uid == portions.c.uid)
                .join(result, result.uid == edge.child_instance_uid)
                .where(
                    *self._scope(edge),
                    *self._scope(material),
                    *self._scope(result),
                    edge.is_deleted.is_(False),
                    edge.relationship_type == "measurement_of_material",
                    material.type == "sample",
                    material.subtype == "gdna",
                    result.is_deleted.is_(False),
                    result.category == "data",
                    result.type == "qc",
                    result.subtype == "dna-quantification",
                    result.json_addl["properties"]["measurement"]["outcome"].astext
                    == "fail",
                )
            )
            for recorded, failure in historical:
                pending.setdefault(
                    failure.uid,
                    {
                        "failed_quant_euid": failure.euid,
                        "edge_euid": recorded.euid,
                        "basis": "measurement_of_material",
                    },
                )
        return {
            uid: obligation for uid, obligation in pending.items() if uid not in cleared
        }

    def _advance_preservation_revision(self, tube):
        # Repeatable-read disposition and quant transactions must contend on a
        # real revision of the tube. Typed edges carry the actual restrictions.
        payload = deepcopy(tube.json_addl or {})
        props = payload.setdefault("properties", {})
        props["source_preservation_revision"] = (
            props.get("source_preservation_revision", 0) + 1
        )
        apply_guarded_fields(
            self.session,
            tube,
            {"json_addl": payload},
            expected_revision=tube.record_revision,
        )

    def tube_preservation(self, tube_euid):
        tube = self._require(tube_euid)
        active = self._source_preservation(tube)
        return {"tube_euid": tube.euid, "active_restrictions": list(active.values())}

    def resolve_source_preservation(self, request):
        tube, failed, passed = (
            self._require(request[key])
            for key in (
                "tube_euid",
                "failed_quant_euid",
                "passing_reextraction_quant_euid",
            )
        )
        lock_records(self.session, [tube, failed, passed])
        if failed.uid not in self._source_preservation(tube):
            raise ValueError(
                "The named gDNA failure does not have an active restriction on this tube"
            )
        if (
            identity(passed)["template_code"] != DNA_QUANT_TEMPLATE
            or properties(passed).get("measurement", {}).get("outcome") != "pass"
        ):
            raise ValueError(
                "Re-extraction requires a recorded passing DNA quantification"
            )
        original = self._lineages_to_child(failed, "measurement_of_material")
        repeated = self._lineages_to_child(passed, "measurement_of_material")
        if (
            len(original) != 1
            or len(repeated) != 1
            or original[0].parent_instance_uid == repeated[0].parent_instance_uid
        ):
            raise ValueError(
                "A re-extraction requires a distinct quantified material portion"
            )
        material = repeated[0].parent_instance
        if failed.uid not in {
            edge.parent_instance_uid
            for edge in self._lineages_to_child(
                material, "reextraction_for_failed_quant"
            )
        }:
            raise ValueError(
                "The passing gDNA must come from the explicitly requested re-extraction for this failure"
            )
        self._edge(failed, self.receipt, "resolved_failed_quant")
        self._edge(passed, self.receipt, "passing_reextraction")
        self._edge(self.receipt, tube, "source_preservation_resolved")
        self._advance_preservation_revision(tube)
        return {
            "tube": identity(tube),
            "failed_quant": identity(failed),
            "passing_reextraction": identity(passed),
        }

    def _allow_tube_destruction(self, tube):
        from bloom_lims.domain.bench_disposition import enforce_disposal

        enforce_disposal(self, tube)
        active = self._source_preservation(tube)
        if active:
            raise ValueError(
                "Preserve the source tube for failed gDNA quant "
                + ", ".join(item["failed_quant_euid"] for item in active.values())
            )

    def record_pool_scope(self, request):
        from bloom_lims.domain.labware_projection import LabwareProjection
        from bloom_lims.domain.pool_history import qualification
        from bloom_lims.domain.pool_policy import governs

        selected = [self._require(k) for k in request["scope"]["pool_material_euids"]]
        lock_records(self.session, selected)
        projection = LabwareProjection(self).pre_run_scope(
            request["scope"], sheet_rows=request["sheet_rows"]
        )
        proofs = []
        gated = governs(self, selected, request)
        for pool in selected if gated else []:
            receipt, result = qualification(self, pool)
            self._edge(receipt, self.receipt, "eligibility_of_frozen_pool")
            proofs.append(
                {
                    "pool_euid": pool.euid,
                    "pool_revision": pool.record_revision,
                    "proposal_euid": result["proposal_euid"],
                    "decision_receipt_euid": result["decision_receipt_euid"],
                    "rule_pin": result["rule_pin"],
                }
            )
        projection["pool_qualifications"] = proofs
        if gated and len(selected) > 1:
            from bloom_lims.domain.pool_policy import admit_demux

            projection["common_scope_admission"] = admit_demux(self, request)
        if gated and projection["issues"]:
            raise ValueError(
                "Resolve the submitted member and sheet assignments before finalizing: "
                + json.dumps(projection["issues"])
            )
        if request.get("supersedes_receipt_euid"):
            previous = self._require(request["supersedes_receipt_euid"])
            lock_records(self.session, [previous])
            old = properties(previous).get("result") or {}
            if (old.get("contract"), old.get("platform"), old.get("demux_scope")) != (
                projection["contract"],
                projection["platform"],
                projection["demux_scope"],
            ):
                raise ValueError(
                    "A revised pre-run scope must identify its prior frozen scope"
                )
            if self._lineages_from_parent(previous, "revised_pool_scope"):
                raise RevisionConflict("The prior pre-run scope already has a revision")
            self._edge(previous, self.receipt, "revised_pool_scope")
        for pool in projection["pools"]:
            self._edge(
                self._require(pool["pool_euid"]), self.receipt, "planned_scope_pool"
            )
        for member in projection["members"]:
            self._edge(
                self._require(member["library_euid"]),
                self.receipt,
                "planned_scope_member",
            )
        for euid in projection["excluded_library_euids"]:
            self._edge(self._require(euid), self.receipt, "planned_scope_exclusion")
        projection["approved_sheet"] = self._dewey_evidence(
            self.receipt, request["approved_sheet"], "operator_run_sheet"
        )
        projection["sheet_revision"] = request["approved_sheet"]["revision"]
        return projection

    def transfer_release(self, material):
        from bloom_lims.domain.bench_inventory import origin_portion

        material = origin_portion(self, material)
        assay = properties(material).get("transfer_qc_assay")
        if not assay:
            return None
        results = [
            edge.child_instance
            for edge in self._lineages_from_parent(material, "measurement_of_material")
            if properties(edge.child_instance).get("measurement", {}).get("assay")
            == assay
        ]
        if len(results) != 1:
            raise ValueError(
                f"{material.euid}: transfer requires one unambiguous {assay} QC decision"
            )
        if properties(results[0])["measurement"]["outcome"] != "pass":
            raise ValueError(
                f"{material.euid}: transfer is blocked by failed QC {results[0].euid}"
            )
        return results[0]

    def register_run(self, request):
        instrument = self._require(request["sequencer_euid"])
        pairs = [
            (entry["pool_material_euid"], entry["flowcell_euid"])
            for entry in [request, *request.get("additional_loads", [])]
        ]
        if len(set(pairs)) != len(pairs):
            raise ValueError("Supply each pool/carrier loading once")
        pools = {
            key: self._require(key) for key in dict.fromkeys(pool for pool, _ in pairs)
        }
        carriers = {
            key: self._require(key)
            for key in dict.fromkeys(carrier for _, carrier in pairs)
        }
        if (
            (instrument.category, instrument.type) != ("equipment", "sequencer")
            or any(
                (obj.category, obj.type) != ("material", "pool")
                for obj in pools.values()
            )
            or any(
                (obj.category, obj.type) != ("container", "flowcell")
                for obj in carriers.values()
            )
        ):
            raise ValueError(
                "Run registration requires typed pools, carriers and a sequencing instrument"
            )
        resources = [instrument, *pools.values(), *carriers.values()]
        if any(
            properties(obj).get("platform") != request["platform"] for obj in resources
        ):
            raise ValueError("Pools, carriers and instrument platforms must agree")
        lock_records(self.session, resources)
        from bloom_lims.domain.forecast_scope import check_acquisition
        from bloom_lims.domain.pool_history import qualification
        from bloom_lims.domain.pool_policy import governs

        check_acquisition(self, request, pools.values(), carriers.values(), instrument)
        planned_memberships = []
        for pool in pools.values():
            if not governs(self, [pool], request):
                continue
            witness, r = qualification(self, pool)
            self._edge(witness, self.receipt, "eligible_pool_at_run_planning")
            planned_memberships.append(
                {
                    "pool_euid": pool.euid,
                    "pool_revision": pool.record_revision,
                    "decision_receipt_euid": r["decision_receipt_euid"],
                    "members": r["members"],
                }
            )
        description = request.get("description")
        if description is None and request.get("demonstration"):
            description = "Demo / user testing"
        notes = {"registration_kind": "planned"}
        if description is not None:
            notes["description"] = description
        run = self._make(request["template_code"], request["name"], notes)
        if (run.category, run.type) != ("data", "sequencing-run") or properties(
            run
        ).get("platform") != request["platform"]:
            raise ValueError(
                "Run template must match the platform's typed sequencing-run definition"
            )
        for pool in pools.values():
            self._edge(pool, run, "run_pool")
        for carrier in carriers.values():
            self._edge(carrier, run, "run_flowcell")
        self._edge(instrument, run, "run_sequencer")
        for pool_euid, carrier_euid in pairs:
            self._link_once(pools[pool_euid], carriers[carrier_euid], "flowcell_pool")
        return {
            "run": identity(run),
            "pool": identity(pools[request["pool_material_euid"]]),
            "flowcell": identity(carriers[request["flowcell_euid"]]),
            "sequencer": identity(instrument),
            "loads": [{"pool_euid": p, "carrier_euid": c} for p, c in pairs],
            "planned_pool_memberships": planned_memberships,
        }

    def edit_properties(self, request):
        obj = self._require(request["euid"])
        if obj.type == "seq-data-xfer":
            raise ValueError("Transfer events must be recorded by the OWY registrar")
        if obj.type == "bench-work":
            raise ValueError(
                "Bench item and allocation state changes through their owning commands"
            )
        updates, clears = request.get("properties", {}), request.get("clear_paths", [])
        if identity(obj)["template_code"] == RECEIPT_TEMPLATE:
            raise ValueError(
                "An operation receipt is immutable. Correct the source using a new native operation."
            )
        lock_records(self.session, [obj])
        reserved = {
            "atlas_plate_disposition",
            "receiving_tube_disposition_revision",
            "position",
            "geometry",
            "capacity",
            "labware_contract",
            "platform",
            "source_preservation_revision",
            "physical_run_key",
            "observed_identifier",
            "identifier_source",
            "physical_location_revision",
            "physical_index_assignment_revision",
            "material_occupancy_revision",
            "ordered_disposition_revision",
            "bench_disposition_decision_revision",
            "inventory_quantity_revision",
            "bench_storage_designation",
        }
        if (obj.category, obj.type) == ("data", "qc"):
            reserved.add("measurement")
        reserved.add("transfer_qc_assay")
        if "registration_contract" in properties(obj):
            reserved.update(
                {
                    "registration_kind",
                    "source_system",
                    "run_name",
                    "run_type",
                    "storage_uri",
                    "dataset_revision",
                    "source_fingerprint",
                    "registration_contract",
                }
            )
        if obj.type == "reagent" and (
            "sequencing_index" in updates
            or any(p.split(".")[0] == "sequencing_index" for p in clears)
        ):
            applied = self._lineages_from_parent(obj, "indexed_with")
            holders = self._lineages_to_child(obj, HOLD)
            stock = any(
                self._lineages_from_parent(e.parent_instance, "index_stock_map")
                for h in holders
                for e in self._lineages_to_child(h.parent_instance, FIXED_MEMBERSHIP)
            )
            if applied or stock:
                raise ValueError(
                    "Registered stock and physically applied index identities are immutable. Register a correction separately."
                )
        if obj.type == "pool":
            reserved.add("pool_membership_revision")
        if any(path.split(".")[0] in reserved for path in (*updates, *clears)):
            raise ValueError(
                "Fixed geometry, capacity, platform and model contract are immutable. Use the owning operation for QC and run evidence."
            )
        disposing = False
        if obj.type == "tube" and request.get("bstatus") is not None:
            previously_disposed = (
                obj.bstatus or ""
            ).strip().lower() in DESTRUCTION_STATES
            requests_disposition = (
                request["bstatus"].strip().lower() in DESTRUCTION_STATES
            )
            if previously_disposed and not requests_disposition:
                raise ValueError(
                    "A physical tube destruction remains part of this tube's history"
                )
            disposing = requests_disposition and not previously_disposed
            if disposing:
                self._allow_tube_destruction(obj)
        changes = {}
        if updates or clears:
            payload = deepcopy(obj.json_addl)
            payload["properties"] = _merge_properties(properties(obj), updates)
            for path in clears:
                keys, cursor = path.split("."), payload["properties"]
                if any(not key for key in keys):
                    raise ValueError("clear_paths must name explicit property paths")
                for key in keys[:-1]:
                    if not isinstance(cursor.get(key), dict):
                        raise ValueError(f"Property path does not exist: {path}")
                    cursor = cursor[key]
                if keys[-1] not in cursor:
                    raise ValueError(f"Property path does not exist: {path}")
                del cursor[keys[-1]]
            changes["json_addl"] = payload
        if request.get("name") is not None:
            changes["name"] = request["name"]
        if request.get("bstatus") is not None:
            changes["bstatus"] = request["bstatus"]
        update_object(
            self.session,
            ObjectSelector(euid=obj.euid, record_type="instance"),
            changes,
            actor=self.email,
            dry_run=False,
            expected_revision=request["expected_revision"],
        )
        if disposing:
            # Closing a placement advances the tube revision, so apply the caller's
            # expected revision to the status change first, in this same transaction.
            from bloom_lims.domain.bench_disposition import close_original

            self._edge(self.receipt, obj, "recorded_tube_destruction")
            close_original(self, obj, "destroyed", None, request["correction_reason"])
        return {"object": identity(obj)}

    def workset_members(self, request):
        workset = self._require(request["workset_euid"])
        if (workset.category, workset.type) != ("subject", "workset"):
            raise ValueError("Membership requires a typed workset")
        members = [self._require(euid) for euid in request["member_euids"]]
        lock_records(self.session, [workset, *members])
        if workset.uid in {member.uid for member in members}:
            raise ValueError("A workset cannot contain itself")
        existing = {
            edge.child_instance_uid
            for edge in self._lineages_from_parent(workset, WORKSET_MEMBERSHIP)
        }
        for member in members:
            if member.uid not in existing:
                self._edge(workset, member, WORKSET_MEMBERSHIP)
                existing.add(member.uid)
        return {
            "workset": identity(workset),
            "members": [identity(member) for member in members],
        }

    def owner_spec(self, euid):
        versions = properties(self.receipt)["command"]["request"].get(
            "euid_spec_versions", {}
        )
        if not versions.get(euid):
            raise ValueError(
                "Supply the owner's euid_spec_versions entry for each external target"
            )
        return versions[euid]

    def attach_reference(self, request):
        spec = (
            request["target_euid_spec_version"]
            if "target_euid_spec_version" in request
            else self.owner_spec(request["target_euid"])
        )
        target = TapDBObjectTarget(
            target_euid_spec_version=spec,
            target_service_id=request["service_id"],
            target_object_euid=request["target_euid"],
            target_tenant_id=UUID(request["target_tenant_id"])
            if request["target_tenant_id"]
            else None,
            target_object_kind=request["object_kind"],
        )
        return self._attach_reference(request, target)

    def change_tube_scan(self, request):
        source = self._holder(request["source_euid"])
        destination = (
            self._holder(request["destination_euid"])
            if request["destination_euid"]
            else None
        )
        if source.type != "tube" or (
            destination is not None and destination.type != "tube"
        ):
            raise ValueError("Select registered tubes for scan changes")
        if destination is not None and destination.uid == source.uid:
            raise ValueError("Choose a different tube")
        authority, relationship = "atlas.tube-scan/v1", "tube_scan"
        target = TapDBObjectTarget(
            target_service_id="dewey",
            target_object_kind="artifact",
            target_object_euid=request["artifact_euid"],
            target_tenant_id=UUID(request["artifact_tenant_id"])
            if request["artifact_tenant_id"]
            else None,
            target_euid_spec_version=request["artifact_euid_spec_version"],
        )
        references = ExternalReferenceService(self.session)
        record = references.resolve(target)
        if record is None:
            raise LookupError("Unknown scan reference")
        edge = self.session.scalar(
            select(generic_instance_lineage)
            .where(
                generic_instance_lineage.euid == request["source_lineage_euid"],
                *self._scope(generic_instance_lineage),
                generic_instance_lineage.parent_instance_uid == source.uid,
                generic_instance_lineage.child_instance_uid == record.uid,
                generic_instance_lineage.relationship_type == relationship,
                generic_instance_lineage.is_deleted.is_(False),
            )
            .with_for_update()
        )
        if edge is None:
            raise RevisionConflict("This scan association has changed")
        destination_link = None
        if destination is not None:
            existing = self.session.scalar(
                select(generic_instance_lineage.uid).where(
                    *self._scope(generic_instance_lineage),
                    generic_instance_lineage.parent_instance_uid == destination.uid,
                    generic_instance_lineage.child_instance_uid == record.uid,
                    generic_instance_lineage.relationship_type == relationship,
                    generic_instance_lineage.is_deleted.is_(False),
                )
            )
            if existing is not None:
                raise RevisionConflict("The destination already has this scan")
            destination_link = self._record_reference(
                {
                    "source_euid": destination.euid,
                    "relationship_type": relationship,
                    "assertion_authority": authority,
                    "source_evidence": self.operation_id,
                },
                target,
            )
        references.detach(
            source,
            target=target,
            relationship_type=relationship,
            assertion_authority=authority,
            deactivated_at=datetime.now(timezone.utc),
            deactivation_provenance=reference_provenance(
                self.receipt, self.operation_id
            ),
            **reference_preconditions(self.session, source, target, relationship),
        )
        return {
            "source": identity(source),
            "deactivated_lineage_euid": edge.euid,
            "destination": destination_link,
            "artifact_euid": request["artifact_euid"],
            "status": "reassigned" if destination is not None else "disassociated",
        }

    def attach_identifier_reference(self, request):
        if request["relationship_type"] == "index_stock_barcode":
            raise ValueError(
                "Register a stock barcode through the index-plate stock command"
            )
        target = ExternalIdentifierTarget(
            namespace=request["namespace"],
            kind=request["kind"],
            value=request["value"],
            scope="tenant",
            tenant_id=self.tenant_id,
            canonical_uri=request["canonical_uri"],
        )
        return self._attach_reference(request, target)

    def _attach_reference(self, request, target):
        if request["assertion_authority"] == OWY_ASSERTION:
            raise PermissionError(
                "Only a sequencing registration can bind a Dewey output"
            )
        return self._record_reference(request, target)

    def _record_reference(self, request, target):
        source = self._require(request["source_euid"])
        outcome = ExternalReferenceService(self.session).attach(
            source,
            ExternalLinkSpec(
                target=target,
                relationship_type=request["relationship_type"],
                assertion_authority=request["assertion_authority"],
                asserted_at=datetime.now(timezone.utc),
                assertion_provenance=reference_provenance(
                    self.receipt, request.get("source_evidence")
                ),
            ),
            **reference_preconditions(
                self.session, source, target, request["relationship_type"]
            ),
        )
        self.created_edges.append(outcome.lineage)
        return {
            "source": identity(source),
            "reference": identity(outcome.reference),
            "reference_edge_euid": outcome.lineage.euid,
            "status": outcome.status,
        }

    def operation_receipt(self, operation_key):
        template = self.template(RECEIPT_TEMPLATE)
        receipt = self.session.scalar(
            select(generic_instance).where(
                *self._scope(generic_instance),
                generic_instance.is_deleted.is_(False),
                generic_instance.template_uid == template.uid,
                generic_instance.identity_key == f"bloom.labware/v2:{operation_key}",
            )
        )
        if receipt is None:
            raise LookupError(
                "No native operation receipt exists for this key in the fresh Bloom deployment"
            )
        return {
            "receipt": identity(receipt),
            "state": properties(receipt)["state"],
            "command": properties(receipt)["command"],
            "result": properties(receipt).get("result"),
        }

    def workset_roster(self, euid):
        workset = self._require(euid)
        if (workset.category, workset.type) != ("subject", "workset"):
            raise ValueError("The object is not a typed workset")
        return {
            "workset": object_payload(workset, "instance"),
            "members": [
                {
                    "object": object_payload(
                        self._require(edge.child_instance.euid), "instance"
                    ),
                    "edge_euid": edge.euid,
                }
                for edge in self._lineages_from_parent(workset, WORKSET_MEMBERSHIP)
            ],
        }

    def material_provenance(self, euid):
        material = self._require(euid)
        if material.category != "material":
            raise ValueError("Material provenance requires a material portion")
        nodes, edges, frontier = {material.euid: material}, {}, [material]
        while frontier:
            current = frontier.pop()
            for edge in self._lineages_to_child(current, DERIVED):
                parent = self._require(edge.parent_instance.euid)
                if parent.category != "material":
                    raise ValueError(
                        "A material derivation edge has a nonmaterial parent"
                    )
                edges[edge.euid] = {
                    "euid": edge.euid,
                    "parent_euid": parent.euid,
                    "child_euid": current.euid,
                    "relationship_type": DERIVED,
                }
                if parent.euid not in nodes:
                    nodes[parent.euid] = parent
                    frontier.append(parent)
        return {
            "schema_version": "bloom.material-provenance/v2",
            "material_euid": euid,
            "objects": [object_payload(node, "instance") for node in nodes.values()],
            "lineages": list(edges.values()),
        }

    def owner_snapshot(self, request):
        """One requested coherent read; no follow-up observations or checksums."""
        # The shared native runtime binds REPEATABLE READ before acquisition.
        objects = {euid: self._require(euid) for euid in request["object_euids"]}
        lineages = []
        for selector in request["lineage_selectors"]:
            parent = objects.get(selector["parent_euid"])
            child = objects.get(selector["child_euid"])
            if parent is None or child is None:
                raise ValueError(
                    "Each lineage endpoint must also be selected in object_euids"
                )
            found = [
                edge
                for edge in self._lineages_from_parent(
                    parent, selector["relationship_type"]
                )
                if edge.child_instance_uid == child.uid
            ]
            if len(found) != 1:
                raise LookupError("Selected native lineage is missing or ambiguous")
            lineages.append(
                {
                    **object_payload(found[0], "lineage"),
                    "parent_euid": parent.euid,
                    "child_euid": child.euid,
                }
            )
        return {
            "schema_version": "bloom.owner-snapshot/v2",
            "isolation": "REPEATABLE READ",
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "tenant_id": str(self.tenant_id),
            "objects": [object_payload(obj, "instance") for obj in objects.values()],
            "lineages": lineages,
        }

    def browse_tubes(self, *, limit, after_created_at=None, after_euid=None):
        tube = generic_instance
        query = select(
            tube.euid, tube.name, tube.subtype, tube.version, tube.created_dt
        ).where(
            *self._scope(tube),
            tube.is_deleted.is_(False),
            tube.category == "container",
            tube.type == "tube",
        )
        if after_created_at is not None:
            query = query.where(
                or_(
                    tube.created_dt < after_created_at,
                    and_(tube.created_dt == after_created_at, tube.euid > after_euid),
                )
            )
        rows = self.session.execute(
            query.order_by(tube.created_dt.desc(), tube.euid.asc()).limit(limit + 1)
        ).all()
        return {
            "custody_tenant_id": str(self.tenant_id),
            "items": [
                {
                    "euid": row.euid,
                    "name": row.name,
                    "subtype": row.subtype,
                    "template_code": f"container/tube/{row.subtype}/{row.version}",
                    "created_at": row.created_dt,
                }
                for row in rows[:limit]
            ],
            "has_more": len(rows) > limit,
        }

    def tube_identity(self, euid):
        tube = self._holder(euid)
        if tube.type != "tube":
            raise ValueError("Tube identity requires a tube")
        references, cursor = [], None
        while True:
            page = ExternalReferenceService(self.session).list_for_source(
                tube, cursor=cursor
            )
            references.extend(page["items"])
            cursor = page["page"]["next_cursor"]
            if cursor is None:
                break
        identifiers = [
            {
                "identifier": {
                    "tenant_id": str(self.tenant_id),
                    "namespace": item["namespace"],
                    "kind": item["kind"],
                    "value": item["value"],
                },
                "identifier_reference_euid": item["external_reference_euid"],
                "identifier_lineage_euid": item["lineage_euid"],
            }
            for item in references
            if item["target_type"] == "opaque" and item["scope"] == "tenant"
        ]
        return {
            "owner_service": "bloom",
            "container_euid": tube.euid,
            "tenant_id": str(self.tenant_id),
            "container_template_code": identity(tube)["template_code"],
            "identifiers": identifiers,
            "object": object_payload(tube, "instance"),
            "references": references,
            "occupants": self.occupants(tube.euid),
        }

    def material_placement(self, euid):
        """Read the actual holder/material lineage and both native endpoints."""
        obj = self._require(euid)
        if (obj.category, obj.type) == ("container", "tube"):
            edges = self._lineages_from_parent(obj, HOLD)
        elif obj.category == "material":
            edges = self._lineages_to_child(obj, HOLD)
        else:
            raise ValueError("Placement lookup requires a tube or material portion")
        if len(edges) > 1:
            raise ValueError("Ambiguous current holder/material relationships")
        relationship = None
        if edges:
            edge = edges[0]
            holder, portion = (
                self._require(edge.parent_instance.euid),
                self._require(edge.child_instance.euid),
            )
            relationship = {
                "container": object_payload(holder, "instance"),
                "material": object_payload(portion, "instance"),
                "lineage": {
                    **object_payload(edge, "lineage"),
                    "parent_euid": holder.euid,
                    "child_euid": portion.euid,
                },
            }
        return {
            "schema_version": "bloom.material-placement/v2",
            "owner_service": "bloom",
            "object": object_payload(obj, "instance"),
            "relationship": relationship,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }

    def reference_sources(
        self,
        *,
        service_id,
        target_euid,
        external_euid_spec_version,
        target_tenant_id,
        object_kind,
        cursor=None,
    ):
        target = TapDBObjectTarget(
            service_id,
            target_euid,
            target_tenant_id,
            object_kind,
            target_euid_spec_version=external_euid_spec_version,
        )
        page = ExternalReferenceService(self.session).find_sources(
            target, cursor=cursor
        )
        items = []
        for match in page["items"]:
            source = self.session.scalar(
                select(generic_instance).where(
                    *self._scope(generic_instance),
                    generic_instance.euid == match["source"]["euid"],
                    generic_instance.is_deleted.is_(False),
                )
            )
            if source is not None:
                items.append(
                    {
                        "object": object_payload(source, "instance"),
                        "reference": match["matched_external_reference"],
                    }
                )
        return {"items": items, "next_cursor": page["page"]["next_cursor"]}
