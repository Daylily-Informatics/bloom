"""Record explicit per-library contributions without promoting a prefix into a file set."""

from collections import Counter, defaultdict


def file_conflicts(rows):
    """An unexpected or unassigned peer can still make a shared file ambiguous."""
    selected = Counter()
    mixed = set()
    for row in rows:
        assignment = row.get("file_membership")
        if not assignment:
            continue
        for member in assignment["files"]:
            selected[member["artifact"]["target_euid"]] += 1
            if member.get("subset_of"):
                mixed.add(member["subset_of"]["target_euid"])
    return mixed | {key for key, count in selected.items() if count > 1}


def membership_issue(platform, assignment, member, conflicts):
    files = assignment["files"]
    if any(item["artifact"]["target_euid"] in conflicts for item in files):
        return "mixed_or_repeated_file"
    controls = {r["control_role"] for r in member["specimens"] if r.get("control_role")}
    if controls and controls != {assignment["purpose"]}:
        return "control_purpose_mismatch"
    if (
        assignment["purpose"] in {"positive_control", "negative_control"}
        and not controls
    ):
        return "control_material_missing"
    if platform == "ILMN":
        pairs = defaultdict(list)
        for item in files:
            if not item.get("lane") or not item.get("pair_id"):
                return "missing_lane_or_pair"
            pairs[item["pair_id"]].append((item["lane"], item["kind"]))
        for mates in pairs.values():
            if len({lane for lane, _ in mates}) != 1 or sorted(
                role for _, role in mates
            ) != ["read_1", "read_2"]:
                return "incomplete_or_ambiguous_pair"
    elif platform in {"ONT", "ULTIMA"}:
        if any(row.get("lane") or row.get("pair_id") for row in files):
            return "unexpected_pair"
        roles = sorted(row["kind"] for row in files)
        if platform == "ULTIMA" and roles != ["aligned_cram", "cram_index"]:
            return "missing_wafer_alignment_or_index"
        if platform == "ONT" and roles not in (
            ["aligned_cram", "cram_index"],
            ["aligned_bam"],
            ["read_1"],
        ):
            return "ambiguous_barcode_files"
    else:
        return "unsupported_platform"
    return None


def record_membership(service, library, member, row, platform, available, conflicts):
    """Only the affected library waits for a correction. Run QC remains independent."""
    assignment = row.get("file_membership")
    if not assignment:
        return {"status": "awaiting_membership", "issue": "no_file_assignment"}
    output = available.get(
        (assignment["prefix_revision_euid"], assignment["transfer_euid"])
    )
    if not output:
        return {"status": "awaiting_membership", "issue": "unavailable_output_revision"}
    issue = membership_issue(platform, assignment, member, conflicts)
    if issue:
        return {"status": "awaiting_membership", "issue": issue}
    tenant = assignment["file_set_tenant_id"]
    if tenant is not None and str(tenant) != str(service.tenant_id):
        raise PermissionError("The member file set belongs to another Dewey tenant")
    if output["transfer_euid"]:
        service._link_once(
            service._require(output["transfer_euid"]),
            service.receipt,
            "reconciled_transfer",
        )
    # Use the existing output binding. A second copy of a revision need not
    # change the library, and a direct S3 output has no transfer attempt.
    revision = {
        "target_euid": output["dewey_prefix_revision_euid"],
        "target_euid_spec_version": output["dewey_euid_spec_version"],
        "target_tenant_id": output["dewey_tenant_id"],
        "object_kind": "prefix_revision",
        "revision": output["dewey_prefix_revision_euid"],
    }
    revision_link = service._dewey_evidence(
        service.receipt, revision, "observed_processing_revision"
    )
    set_link = service._dewey_evidence(
        library,
        {
            "target_euid": assignment["file_set_euid"],
            "target_euid_spec_version": assignment["file_set_euid_spec_version"],
            "target_tenant_id": tenant,
            "object_kind": "set",
            "revision": row["dataset"]["revision"],
        },
        "demultiplexed_file_set",
    )
    files = []
    for item in assignment["files"]:
        edge = service._dewey_evidence(
            library, item["artifact"], "observed_" + item["kind"]
        )
        receipt_edge = service._dewey_evidence(
            service.receipt, item["artifact"], "observed_member_file"
        )
        record = {
            **item,
            "library_edge_euid": edge["reference_edge_euid"],
            "receipt_edge_euid": receipt_edge["reference_edge_euid"],
        }
        if item.get("subset_of"):
            mixed = service._dewey_evidence(
                service.receipt, item["subset_of"], "mixed_file_source"
            )
            record["mixed_source_edge_euid"] = mixed["reference_edge_euid"]
        files.append(record)
    return {
        "status": "assigned",
        "purpose": assignment["purpose"],
        "output": output,
        "library_euid_spec_version": set_link["source"]["euid_spec_version"],
        "revision_edge_euid": revision_link["reference_edge_euid"],
        "file_set_euid": assignment["file_set_euid"],
        "file_set_tenant_id": tenant,
        "file_set_euid_spec_version": assignment["file_set_euid_spec_version"],
        "set_edge_euid": set_link["reference_edge_euid"],
        "files": files,
    }
