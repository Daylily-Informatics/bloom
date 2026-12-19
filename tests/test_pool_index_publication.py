"""Resume an evidence checkpoint without starting a second publication."""

import json

import pytest

from bloom_lims.decisions.pool_indexes.publication import (
    EvidenceStore,
    ProviderUnavailable,
)


def test_pending_checkpoint_requires_original_owner_version(tmp_path):
    store = EvidenceStore("https://owner.invalid", "unused", tmp_path)
    checkpoint = tmp_path / "item.json"
    evidence = {"target_euid": "registered-file", "revision": "one"}
    checkpoint.write_text(json.dumps({"evidence": evidence}))
    with pytest.raises(ProviderUnavailable, match="Reconcile"):
        store.publish(None, "proposal", "evaluation/item", {})
    assert json.loads(checkpoint.read_text())["evidence"] == evidence
    evidence["target_euid_spec_version"] = "2.0.2"
    checkpoint.write_text(json.dumps({"evidence": evidence}))
    assert store.publish(None, "proposal", "evaluation/item", {}) == evidence
