"""Read a quant CSV against the fixed plate selected by an authenticated operator."""

import csv
import io
import re
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from sqlalchemy import select

from bloom_lims.domain.labware import (
    FIXED_MEMBERSHIP,
    HOLD,
    normalize_position,
    properties,
)


def preview_quant_csv(service, request):
    if "tube_euid" in request:
        return preview_tube_quant_csv(service, request)
    plate = service._require(request["plate_euid"])
    if properties(plate).get("atlas_plate_disposition") in {"pending", "failed"}:
        raise ValueError("Only accepted receiving plates can supply gDNA quant input")
    if (plate.category, plate.type) != ("container", "plate"):
        raise ValueError("Select the fixed gDNA quant plate")

    def children(parents, relationship):
        edge, obj = generic_instance_lineage, generic_instance
        return service.session.execute(
            select(edge.parent_instance_uid, obj)
            .join(obj, obj.uid == edge.child_instance_uid)
            .where(
                *service._scope(edge),
                *service._scope(obj),
                edge.is_deleted.is_(False),
                obj.is_deleted.is_(False),
                edge.parent_instance_uid.in_(parents),
                edge.relationship_type == relationship,
            )
        ).all()

    positions = defaultdict(list)
    wells = [
        well
        for _, well in children([plate.uid], FIXED_MEMBERSHIP)
        if well.type == "well"
    ]
    for well in wells:
        position = properties(well)["position"]
        positions[position["row"] + position["column"]].append(well)
    contents = defaultdict(list)
    if wells:
        for holder_uid, material in children([well.uid for well in wells], HOLD):
            contents[holder_uid].append(material)
    reader = csv.DictReader(
        io.StringIO(request["csv_text"].lstrip("\ufeff"), newline=""), strict=True
    )
    selected = [
        request[key]
        for key in (
            "position_column",
            "value_column",
            "well_euid_column",
            "gdna_euid_column",
        )
        if request.get(key)
    ]
    if len(set(selected)) != len(selected) or any(
        (reader.fieldnames or []).count(key) != 1 for key in selected
    ):
        raise ValueError(
            "Selected CSV columns must be distinct and each header must appear exactly once"
        )
    rows, counts = [], Counter()
    try:
        for record in reader:
            result = {
                "source_line": reader.line_num,
                "unit": request["unit"],
                "issues": [],
            }
            rows.append(result)
            if None in record or any(record.get(key) is None for key in selected):
                result["issues"].append("malformed_csv_row")
            address = re.fullmatch(
                r"([A-Za-z])([0-9]+)",
                (record.get(request["position_column"]) or "").strip(),
            )
            if not address or int(address[2]) < 1:
                result["issues"].append("invalid_well_address")
                continue
            position = normalize_position(row=address[1], column=address[2])
            key = position["row"] + position["column"]
            counts[key] += 1
            result.update(address=key, position=position)
            if len(positions[key]) != 1:
                result["issues"].append("unknown_or_ambiguous_plate_well")
                continue
            well = positions[key][0]
            result["well_euid"] = well.euid
            owned = contents[well.uid]
            if len(owned) != 1 or (owned[0].type, owned[0].subtype) != (
                "sample",
                "gdna",
            ):
                result["issues"].append("well_does_not_hold_one_gdna_portion")
                continue
            result["gdna_material_euid"] = owned[0].euid
            for supplied, actual in [
                ("well_euid_column", well.euid),
                ("gdna_euid_column", owned[0].euid),
            ]:
                if (
                    request.get(supplied)
                    and (record.get(request[supplied]) or "").strip() != actual
                ):
                    result["issues"].append("identity_mismatch_" + supplied)
            raw_value = (record.get(request["value_column"]) or "").strip()
            try:
                value = Decimal(raw_value)
            except InvalidOperation:
                value = None
            if value is None or not value.is_finite() or value < 0:
                result["issues"].append("no_numeric_quant_measurement")
            else:
                result["value"] = str(value)
    except csv.Error as exc:
        raise ValueError(
            f"Invalid quant CSV near line {reader.line_num}: {exc}"
        ) from exc
    for row in rows:
        if counts[row.get("address")] > 1:
            row["issues"].append("duplicate_address")
        row["status"] = "pending" if row["issues"] else "ready_for_rule"
    missing = sorted(
        address
        for address, group in positions.items()
        if address not in counts
        and any(
            (item.type, item.subtype) == ("sample", "gdna")
            for well in group
            for item in contents[well.uid]
        )
    )
    return {"plate_euid": plate.euid, "rows": rows, "gdna_wells_without_rows": missing}


def preview_tube_quant_csv(service, request):
    """Identify one incoming gDNA aliquot by its material and tube identities, even if its rack changes."""
    tube = service._holder(request["tube_euid"])
    material = service._content(tube)
    if (
        tube.type != "tube"
        or material.euid != request["gdna_material_euid"]
        or (material.category, material.type, material.subtype)
        != ("material", "sample", "gdna")
    ):
        raise ValueError("Select the tube that holds the identified gDNA portion")
    holder_col, portion_col, value_col = (
        request[k] for k in ("tube_euid_column", "gdna_euid_column", "value_column")
    )
    selected = (holder_col, portion_col, value_col)
    reader = csv.DictReader(
        io.StringIO(request["csv_text"].lstrip("\ufeff"), newline=""), strict=True
    )
    if len(set(selected)) != 3 or any(
        (reader.fieldnames or []).count(key) != 1 for key in selected
    ):
        raise ValueError(
            "Select three distinct CSV columns for the tube EUID, gDNA EUID and value"
        )
    rows = []
    try:
        for record in reader:
            named_tube = (record.get(holder_col) or "").strip()
            named_material = (record.get(portion_col) or "").strip()
            if named_tube != tube.euid and named_material != material.euid:
                continue
            row = {
                "tube_euid": tube.euid,
                "gdna_material_euid": material.euid,
                "row_key": str(reader.line_num),
                "source_line": reader.line_num,
                "unit": request["unit"],
                "issues": [],
            }
            if (named_tube, named_material) != (tube.euid, material.euid):
                row["issues"].append("tube_or_portion_identity_mismatch")
            if None in record or any(record.get(key) is None for key in selected):
                row["issues"].append("malformed_csv_row")
            try:
                value = Decimal((record.get(value_col) or "").strip())
            except InvalidOperation:
                value = None
            if value is None or not value.is_finite() or value < 0:
                row["issues"].append("no_numeric_quant_measurement")
            else:
                row["value"] = str(value)
            rows.append(row)
    except csv.Error as exc:
        raise ValueError(
            f"Invalid quant CSV near line {reader.line_num}: {exc}"
        ) from exc
    for row in rows:
        if len(rows) != 1:
            row["issues"].append("ambiguous_tube_or_portion")
        row["status"] = "pending" if row["issues"] else "ready_for_rule"
    return {"tube_euid": tube.euid, "gdna_material_euid": material.euid, "rows": rows}
