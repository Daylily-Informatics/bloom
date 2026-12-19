"""Dated physical contribution evidence. Only Atlas can authorize an ORDER.request."""

from __future__ import annotations

from dataclasses import dataclass

from daylily_tapdb.models.instance import generic_instance
from sqlalchemy import select

from bloom_lims.domain.labware import DERIVED, FIXED_MEMBERSHIP, HOLD
from bloom_lims.domain.pool_history import parent_edges_at

CONTRACT = "bloom.labware-contributions/v1"


class EvidenceUnavailable(Exception):
    """The owner cannot prove a single physical contribution."""


class EvidenceTruncated(EvidenceUnavailable):
    """Proof would require more records than the requested budget."""


def _single(edges):
    if len(edges) != 1:
        raise EvidenceUnavailable
    return edges[0]


def _at(obj, cutoff):
    return obj.created_dt is not None and (cutoff is None or obj.created_dt <= cutoff)


def _visible(service, obj, cutoff):
    return (
        obj is not None
        and obj.tenant_id == service.tenant_id
        and obj.domain_code == service.domain_code
        and obj.issuer_app_code == service.owner_repo_name
        and not obj.is_deleted
        and _at(obj, cutoff)
    )


def _immutable(edges, cutoff):
    # Holder ownership and permanent membership do not move. A revised
    # relationship whose prior state is unavailable cannot establish proof.
    edge = _single([item for item in edges if _at(item, cutoff)])
    if edge.is_deleted or (
        cutoff is not None
        and edge.record_revision != 1
        and (edge.modified_dt is None or edge.modified_dt > cutoff)
    ):
        raise EvidenceUnavailable
    return edge


@dataclass
class Contribution:
    plate: generic_instance
    well: generic_instance
    occupant: generic_instance
    membership: object
    holding: object
    upstream: list

    @property
    def tube(self):
        return self.upstream[-1].parent_instance

    @property
    def biospecimen(self):
        return self.upstream[-1].child_instance

    def evidence(self):
        edges = [self.membership, self.holding, *self.upstream]
        materials = [self.occupant.euid] + [
            link.parent_instance.euid for link in self.upstream[:-1]
        ]
        return {
            "tube_euid": self.tube.euid,
            "biospecimen_euid": self.biospecimen.euid,
            "occupant_euid": self.occupant.euid,
            "recorded_at": max(edge.created_dt for edge in edges).isoformat(),
            "node_euids": [self.plate.euid, self.well.euid, *materials, self.tube.euid],
            "material_euids": materials,
            "edge_euids": [edge.euid for edge in edges],
            "relationships": [
                {
                    "euid": edge.euid,
                    "relationship_type": edge.relationship_type,
                    "parent_euid": edge.parent_instance.euid,
                    "child_euid": edge.child_instance.euid,
                    "recorded_at": edge.created_dt.isoformat(),
                }
                for edge in edges
            ],
        }


def trace_contribution(service, start_euid, focus_euid, as_of, max_nodes):
    """Trace one occupied well back to a single physical source, never its peers."""
    obj = generic_instance
    selected = service.session.scalars(
        select(obj).where(
            *service._scope(obj),
            obj.euid.in_((start_euid, focus_euid)),
            obj.category == "container",
            obj.is_deleted.is_(False),
        )
    )
    records = {item.euid: item for item in selected if _at(item, as_of)}
    plate, well = records.get(start_euid), records.get(focus_euid)
    if plate is None or plate.type != "plate" or well is None or well.type != "well":
        raise EvidenceUnavailable
    membership = _immutable(service._lineages_to_child(well, FIXED_MEMBERSHIP), as_of)
    if membership.parent_instance_uid != plate.uid:
        raise EvidenceUnavailable
    holding = _immutable(
        service._lineages_from_parent(well, HOLD, include_deleted=True), as_of
    )
    occupant = holding.child_instance
    if not _visible(service, occupant, as_of) or occupant.category != "material":
        raise EvidenceUnavailable
    if _immutable(service._lineages_to_child(occupant, HOLD), as_of).uid != holding.uid:
        raise EvidenceUnavailable

    current, cutoff = occupant, as_of
    seen = {plate.uid, well.uid}
    upstream = []
    while True:
        if current.uid in seen or current.type in {"pool", "control"}:
            raise EvidenceUnavailable
        seen.add(current.uid)
        # The final original holder is also a native record in the proof.
        if len(seen) + 1 > max_nodes:
            raise EvidenceTruncated
        parents, unknown = parent_edges_at(service, current, cutoff)
        if unknown:
            raise EvidenceUnavailable
        if not parents:
            break
        link = _single(parents)
        source = link.parent_instance
        if (
            link.relationship_type != DERIVED
            or not _at(link, cutoff)
            or not _visible(service, source, link.created_dt)
            or source.category != "material"
        ):
            raise EvidenceUnavailable
        upstream.append(link)
        # The predecessor's composition is the one at the recorded transfer.
        current, cutoff = source, link.created_dt

    if current.type != "specimen" and (current.type, current.subtype) != (
        "sample",
        "gdna",
    ):
        raise EvidenceUnavailable
    ownership = _immutable(service._lineages_to_child(current, HOLD), cutoff)
    tube = ownership.parent_instance
    if (
        not _visible(service, tube, cutoff)
        or tube.category != "container"
        or tube.type != "tube"
        or _immutable(
            service._lineages_from_parent(tube, HOLD, include_deleted=True), cutoff
        ).uid
        != ownership.uid
    ):
        raise EvidenceUnavailable
    upstream.append(ownership)
    return Contribution(plate, well, occupant, membership, holding, upstream)


def contribution_candidates(service, *, start_euid, focus_euid, as_of, max_nodes):
    payload = {
        "contract": CONTRACT,
        "service_id": "bloom",
        "tenant_id": str(service.tenant_id),
        "start_euid": start_euid,
        "focus_euid": focus_euid,
        "as_of": as_of.isoformat() if as_of is not None else None,
        "max_nodes": max_nodes,
        "truncated": False,
        "candidates": [],
    }
    try:
        proof = trace_contribution(service, start_euid, focus_euid, as_of, max_nodes)
    except EvidenceUnavailable as exc:
        payload["truncated"] = isinstance(exc, EvidenceTruncated)
        return payload
    payload["candidates"].append(proof.evidence())
    return payload


def _next_contribution(service, material, cutoff):
    links = [
        edge
        for edge in service._lineages_from_parent(
            material, DERIVED, include_deleted=cutoff is not None
        )
        if _at(edge, cutoff)
    ]
    if not links:
        return None
    edge = _single(links)
    child = edge.child_instance
    if not _visible(service, child, cutoff) or child.category != "material":
        raise EvidenceUnavailable
    # A direct member edge proves this particular contribution, including at
    # a pool. Never use it to authorize any other input or the pool's outputs.
    parents, unknown = parent_edges_at(service, child, cutoff)
    if unknown or not any(item.uid == edge.uid for item in parents):
        raise EvidenceUnavailable
    if child.type != "pool" and len(parents) != 1:
        raise EvidenceUnavailable
    return edge


def project_contribution(
    service,
    *,
    start_euid,
    focus_euid,
    tube_euid,
    biospecimen_euid,
    material_focus_euid,
    as_of,
    max_nodes,
    parent_depth,
    depth,
):
    try:
        proof = trace_contribution(service, start_euid, focus_euid, as_of, max_nodes)
    except EvidenceUnavailable as exc:
        raise LookupError("Physical contribution unavailable") from exc
    if (
        (tube_euid, biospecimen_euid) != (proof.tube.euid, proof.biospecimen.euid)
        or material_focus_euid is not None
        and material_focus_euid != proof.occupant.euid
    ):
        raise LookupError("Physical contribution unavailable")

    nodes = [proof.plate, proof.well, proof.occupant]
    edges = [proof.membership, proof.holding]
    if material_focus_euid is not None:
        for link in proof.upstream[:parent_depth]:
            nodes.append(link.parent_instance)
            edges.append(link)

    # Context remains visible at 0/0. A well-rooted query still spends one
    # outgoing relationship reaching its contents. Do not reverse direction.
    remaining = depth if material_focus_euid is not None else max(0, depth - 1)
    seen = {obj.uid for obj in nodes}
    current = proof.occupant
    truncated = boundary = False
    for _ in range(remaining):
        try:
            edge = _next_contribution(service, current, as_of)
        except EvidenceUnavailable:
            boundary = True
            break
        if edge is None:
            break
        if edge.child_instance_uid in seen:
            boundary = True
            break
        if len(nodes) == max_nodes:
            truncated = True
            break
        current = edge.child_instance
        seen.add(current.uid)
        nodes.append(current)
        edges.append(edge)
        if current.type == "pool":
            boundary = True
            break
    return (proof.plate, nodes, edges, truncated, {proof.well.euid}), boundary
