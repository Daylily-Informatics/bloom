"""Physical index plate stock and immutable, operator-supplied plate definitions."""

import csv
import hashlib
import io
import json
import re

from daylily_tapdb.external_references import (
    ExternalIdentifierTarget,
    ExternalReferenceService,
)
from daylily_tapdb.revisions import lock_records

from bloom_lims.domain.bench_fulfillment import workflow_reference
from bloom_lims.domain.labware import LabwareService, properties
from bloom_lims.domain.sequencing_indexes import PROFILES, effective_index
from bloom_lims.domain.workflow_evidence import bloom_reference

PLATE_TEMPLATE = "container/plate/fixed-plate-96/2.1"
REAGENT_TEMPLATES = {
    "ILMN": "material/reagent/ilmn-dual-index/2.1",
    "ONT": "material/reagent/ont-barcode/2.1",
    "ULTIMA": "material/reagent/ultima-index/2.1",
}
SOURCE = "index_stock_map"
BARCODE = "index_stock_barcode"


def scoped_key(family, *parts):
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    return "bloom.index-stock/" + family + ":" + hashlib.sha256(encoded).hexdigest()


def coordinate(value):
    m = re.fullmatch(r"([A-Ha-h])0?([1-9]|1[0-2])", str(value).strip())
    if not m:
        raise ValueError(f"Invalid 96-well stock position {value!r}")
    return m[1].upper() + m[2].zfill(2)


def parse_map(request):
    profile = request["profile"]
    platform, fields = PROFILES[profile]
    if platform != request["platform"]:
        raise ValueError("The stock profile and sequencer platform disagree")
    for key in ("namespace", "catalog_name", "revision", "filename"):
        if not request[key].strip() or request[key] != request[key].strip():
            raise ValueError(f"{key} must contain exact nonblank text")
    reader = csv.reader(
        io.StringIO(request["content"].removeprefix("\ufeff"), newline=""),
        delimiter="," if request["format"] == "csv" else "\t",
        strict=True,
    )
    expected = {"well", *fields}
    rows = {}
    try:
        header = [h.strip() for h in next(reader, [])]
        if len(header) != len(expected) or set(header) != expected:
            raise ValueError(
                "Expected unique column names: " + ", ".join(("well", *fields))
            )
        for raw in reader:
            if not raw or all(not cell.strip() for cell in raw):
                continue
            if len(raw) != len(header):
                raise ValueError(
                    f"Line {reader.line_num} has {len(raw)} values for {len(header)} columns"
                )
            row = dict(zip(header, (cell.strip() for cell in raw)))
            well = coordinate(row.pop("well"))
            if well in rows:
                raise ValueError(f"Line {reader.line_num}: repeated well {well}")
            index = {**row, "profile": profile}
            try:
                effective_index(platform, index)
            except ValueError as exc:
                raise ValueError(f"Line {reader.line_num}, well {well}: {exc}") from exc
            for field in fields:
                if "sequence" in field.lower():
                    index[field] = index[field].upper()
            rows[well] = {"well": well, "sequencing_index": index}
    except csv.Error as exc:
        raise ValueError(
            f"Invalid delimited text on line {reader.line_num}: {exc}"
        ) from exc
    if not rows:
        raise ValueError("The map contains no index assignments")
    return {
        "platform": platform,
        "profile": profile,
        "namespace": request["namespace"],
        "catalog_name": request["catalog_name"],
        "revision": request["revision"],
        "filename": request["filename"],
        "rows": [rows[pos] for pos in sorted(rows)],
    }


def map_result(service, euid):
    record = service._require(euid)
    data = properties(record)
    if (
        data.get("state") != "complete"
        or data.get("command", {}).get("method") != "register_index_map"
    ):
        raise ValueError("Select a completed stock map revision")
    return record, data["result"]


def stock_target(service, namespace, value):
    return ExternalIdentifierTarget(
        namespace=namespace,
        kind="index_stock_plate_barcode",
        value=value,
        scope="tenant",
        tenant_id=service.tenant_id,
    )


def locate_stock(service, selector):
    if selector.get("euid"):
        obj = service._require(selector["euid"])
    else:
        target = stock_target(service, selector["namespace"], selector["barcode"])
        found = ExternalReferenceService(service.session).find_sources(
            target,
            relationship_type=BARCODE,
            assertion_authority="bloom.index-stock/v1",
            limit=2,
        )
        if len(found["items"]) != 1 or found["page"]["next_cursor"]:
            raise ValueError(
                "The issuer-qualified barcode does not resolve to exactly one stock plate"
            )
        obj = service._require(found["items"][0]["source"]["euid"])
    links = service._lineages_from_parent(obj, SOURCE)
    if obj.type != "plate" or len(links) != 1:
        raise ValueError("Select an actual stock plate with one recorded map revision")
    return obj, map_result(service, links[0].child_instance.euid)[1]


def stock_well(service, plate, address):
    pos = coordinate(address)
    return service.position_object(plate.euid, row=pos[0], column=pos[1:])


class IndexStockService(LabwareService):
    supplemental_action: dict | None = None

    supported_operations = LabwareService.supported_operations | {
        "register_index_map",
        "make_index_stock",
        "assign_stock_indexes",
        "compose_library_pool",
        "prepare_pool_proposal",
        "register_pool_proposal_origin",
        "record_pool_decision",
        "record_pool_draw",
        "create_plan_picker",
        "select_plan_items",
        "prepare_demux_proposal",
        "request_pooling",
        "claim_pooling_demand",
        "release_pooling_demand",
    }

    def request_pooling(self, request):
        from bloom_lims.domain.pooling_queue import create

        return create(self, request)

    def claim_pooling_demand(self, request):
        from bloom_lims.domain.pooling_queue import change_claim

        return change_claim(self, request, releasing=False)

    def release_pooling_demand(self, request):
        from bloom_lims.domain.pooling_queue import change_claim

        return change_claim(self, request, releasing=True)

    def prepare_demux_proposal(self, r):
        from bloom_lims.domain.pool_policy import demux_proposal

        return demux_proposal(self, r)

    def create_plan_picker(self, r):
        from bloom_lims.domain.plan_picker import create

        return create(self, r)

    def select_plan_items(self, r):
        from bloom_lims.domain.plan_picker import select_items

        return select_items(self, r)

    def record_pool_draw(self, request):
        from bloom_lims.domain.pool_history import record_draw

        return record_draw(self, request)

    def prepare_pool_proposal(self, request):
        from bloom_lims.domain.pool_policy import prepare

        return prepare(self, request)

    def register_pool_proposal_origin(self, request):
        from bloom_lims.domain.pool_policy import register_origin

        return register_origin(self, request)

    def record_pool_decision(self, request):
        from bloom_lims.domain.pool_policy import save_decision

        return save_decision(self, request)

    def register_index_map(self, request):
        result = parse_map(request)
        reagent_code = REAGENT_TEMPLATES[result["platform"]]
        if result["profile"] == "ilmn-single-i7":
            reagent_code = "material/reagent/ilmn-single-index/2.1"
        templates = {}
        for role, code in [("plate", PLATE_TEMPLATE), ("reagent", reagent_code)]:
            definition = self.template(code)
            templates[role] = {
                "code": code,
                "euid": definition.euid,
                "revision": definition.record_revision,
            }
        source = request.get("source_file")
        if source:
            if source["object_kind"] != "file":
                raise ValueError("A source file must identify a Dewey file revision")
            self._dewey_evidence(self.receipt, source, "index_map_upload")
        return {
            **result,
            "map_euid": self.receipt.euid,
            "templates": templates,
            "registered_at": self.receipt.created_dt.isoformat(),
            "operator": self.email,
        }

    def make_index_stock(self, request):
        record, mapping = map_result(self, request["map_euid"])
        for pinned in mapping["templates"].values():
            current = self.template(pinned["code"])
            if (current.euid, current.record_revision) != (
                pinned["euid"],
                pinned["revision"],
            ):
                raise ValueError(
                    "A pinned physical template changed; register a new map revision"
                )
        output = []
        for spec in request["copies"]:
            name = spec["name"].strip()
            if not name:
                raise ValueError("Each copy needs a name")
            barcode = spec.get("barcode")
            claim_key = (
                scoped_key("barcode", barcode["namespace"], barcode["value"])
                if barcode
                else None
            )
            plate = self._make(
                mapping["templates"]["plate"]["code"], name, identity_key=claim_key
            )
            self._edge(plate, record, SOURCE)
            plan = request.get("preparation_plan")
            if plan is not None:
                workflow_reference(self, plate, plan, "prepared_by_plan")
            if barcode:
                target = stock_target(self, barcode["namespace"], barcode["value"])
                self._attach_reference(
                    {
                        "source_euid": plate.euid,
                        "relationship_type": BARCODE,
                        "assertion_authority": "bloom.index-stock/v1",
                        "source_evidence": self.operation_id,
                    },
                    target,
                )
            wells = self._plate_wells(plate)
            entries = []
            for row in mapping["rows"]:
                address = row["well"]
                well = wells[address]
                reagent = self._make(
                    mapping["templates"]["reagent"]["code"],
                    name + " " + address,
                    {"sequencing_index": row["sequencing_index"]},
                )
                self._own(well, reagent)
                entries.append(
                    {**row, "well_euid": well.euid, "reagent_euid": reagent.euid}
                )
            output.append(
                {
                    "plate_euid": plate.euid,
                    **(
                        {
                            "stock": bloom_reference(
                                plate, "index-stock-plate", self.receipt.euid
                            ),
                            "preparation_plan": plan,
                        }
                        if plan is not None
                        else {}
                    ),
                    "name": name,
                    "barcode": barcode,
                    "platform": mapping["platform"],
                    "profile": mapping["profile"],
                    "wells": entries,
                }
            )
        return {"map_euid": record.euid, "plates": output}

    def resolve_stock(self, selector):
        plate, mapping = locate_stock(self, selector)
        wells = self._plate_wells(plate)
        rows = []
        for row in mapping["rows"]:
            well = wells[row["well"]]
            reagent = self._content(well)
            if properties(reagent).get("sequencing_index") != row["sequencing_index"]:
                raise ValueError(
                    f"Stock well {row['well']} disagrees with its pinned index map"
                )
            rows.append({**row, "well_euid": well.euid, "reagent_euid": reagent.euid})
        return {
            "plate_euid": plate.euid,
            "name": plate.name,
            "map_euid": mapping["map_euid"],
            "platform": mapping["platform"],
            "profile": mapping["profile"],
            "wells": rows,
        }

    def assign_stock_indexes(self, request):
        plate, mapping = locate_stock(self, request["stock_plate"])
        positions = self._plate_wells(plate)
        targets = request["assignments"]
        if len({r["library_well_euid"] for r in targets}) != len(targets):
            raise ValueError(
                "Each selected library well must have exactly one index assignment"
            )
        rows = []
        for assignment in targets:
            pos = coordinate(assignment["source_well"])
            source = positions[pos]
            dest = self._holder(assignment["library_well_euid"])
            rows.append((source, dest))
        lock_records(self.session, [plate, *(v for pair in rows for v in pair)])
        assignments = []
        for source, dest in rows:
            index = self.associate_index(
                {"reagent_well_euid": source.euid, "library_well_euid": dest.euid}
            )
            assignments.append(
                {
                    "library_euid": index["library"]["euid"],
                    "library_well_euid": dest.euid,
                    "stock_well_euid": source.euid,
                    "reagent_euid": index["reagent"]["euid"],
                    "index_edge_euid": index["index_edge_euid"],
                    "shared_use": index["shared_use"],
                }
            )
        return {
            "plate_euid": plate.euid,
            "map_euid": mapping["map_euid"],
            "assignments": assignments,
        }

    def compose_library_pool(self, request):
        from bloom_lims.domain.library_pool import compose

        return compose(self, request)
