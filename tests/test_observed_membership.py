"""Normalized observed assignments and independent eligibility within a pool."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from bloom_lims.domain.observed_membership import (
    file_conflicts,
    membership_issue,
    record_membership,
)
from bloom_lims.domain.pool_reconciliation import PoolReconciliationService


def assignment(library):
    return {
        "prefix_revision_euid": "revision",
        "transfer_euid": None,
        "purpose": "production",
        "file_set_euid": "set-" + library,
        "file_set_tenant_id": "tenant",
        "file_set_euid_spec_version": "spec",
        "files": [
            {
                "artifact": {"target_euid": library + "-" + role},
                "kind": role,
                "lane": "1",
                "pair_id": "pair-" + library,
                "scope": "single_library",
            }
            for role in ("read_1", "read_2")
        ],
    }


def test_independent_members_share_prefix_and_well_address_but_keep_their_plates():
    selected = []
    service = SimpleNamespace(
        tenant_id="tenant",
        receipt=SimpleNamespace(euid="receipt"),
        _require=lambda key: key,
        _edge=lambda *args: None,
        _dewey_evidence=lambda obj, pin, role: {
            "reference_edge_euid": (obj, pin["target_euid"], role),
            "source": {"euid_spec_version": "spec"},
        },
    )
    snapshot = {
        "issues": [],
        "platform": "ILMN",
        "members": [],
        "pools": [{"pool_euid": "pool"}],
        "sheet_rows": [],
    }
    request = {
        "intent_receipt_euid": "frozen",
        "observed_run_euid": "run",
        "demux_scope": "scope",
        "observed_instrument_euid": "sequencer",
        "observed_carrier_euid": "carrier",
        "mode": "observed",
        "rows": selected,
    }
    for key, sequence in (("ordered", "AACG"), ("peer", "GATA")):
        index = {"i7_sequence": sequence, "i5_sequence": "TCAG"}
        snapshot["members"].append(
            {
                "library_euid": key,
                "sequencing_index": index,
                "specimens": [{"specimen_euid": key}],
                "lineage_issues": [],
                "library_location": {"plate_euid": "plate-" + key, "address": "A01"},
            }
        )
        snapshot["sheet_rows"].append(
            {"row_key": key, "library_euid": key, "sequencing_index": index}
        )
        selected.append(
            {
                "row_key": key,
                "sheet_member_key": key,
                "sequencing_index": index,
                "dataset": {"target_euid": "common-prefix", "revision": "one"},
                "file_membership": assignment(key),
            }
        )
    selected[1]["file_membership"]["files"].pop()
    output = {
        "dewey_prefix_revision_euid": "revision",
        "dewey_euid_spec_version": "spec",
        "dewey_tenant_id": "tenant",
        "transfer_euid": None,
    }
    result = PoolReconciliationService._attribute_members(
        service, request, snapshot, False, {("revision", None): output}
    )
    ordered, peer = result["members"]
    assert ordered["file_membership"]["status"] == "assigned"
    assert peer["file_membership"]["issue"] == "incomplete_or_ambiguous_pair"
    assert [
        row["contribution"]["library_location"]["plate_euid"]
        for row in result["members"]
    ] == ["plate-ordered", "plate-peer"]


def test_shared_file_requires_its_own_registered_subset():
    ordered, peer = assignment("ordered"), assignment("peer")
    peer["files"][0] = deepcopy(ordered["files"][0])
    conflicts = file_conflicts([{"file_membership": item} for item in (ordered, peer)])
    assert conflicts == {"ordered-read_1"}
    assert (
        membership_issue("ILMN", ordered, {"specimens": []}, conflicts)
        == "mixed_or_repeated_file"
    )


@pytest.mark.parametrize("purpose", ["production", "screening"])
def test_control_cannot_supply_a_production_or_screening_assignment(purpose):
    item = assignment("control")
    item["purpose"] = purpose
    assert (
        membership_issue(
            "ILMN", item, {"specimens": [{"control_role": "positive_control"}]}, set()
        )
        == "control_purpose_mismatch"
    )


def test_an_unregistered_copy_cannot_supply_a_revision():
    row = {"file_membership": assignment("ordered")}
    row["file_membership"]["transfer_euid"] = "another-transfer"
    result = record_membership(
        None, None, None, row, "ILMN", {("revision", None): {}}, set()
    )
    assert result["issue"] == "unavailable_output_revision"
