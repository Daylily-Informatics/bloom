"""Current Bloom selectors, mixed-version responses and isolated local policy."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from daylily_tapdb.cli.db_config import get_db_config
from daylily_tapdb.euid import HISTORICAL_SPEC_VERSION, SPEC_VERSION
from daylily_tapdb.issuance import IssuanceProfile

from bloom_lims.domain.labware import identity
from tests.support.runtime import create_temp_tapdb_config

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _profile() -> IssuanceProfile:
    path = PROJECT_ROOT / "tests" / "support" / "meridian" / "issuance_profile.json"
    return IssuanceProfile.from_mapping(json.loads(path.read_text()))


def test_local_issuer_preserves_the_eight_assigned_roles() -> None:
    profile = _profile()
    assert profile.version == 2 and profile.mode == "canonical"
    assert profile.spec_version == "2.0.0" and profile.site == "Z"
    assert profile.registry_revision == "bloom-z-fixture-1"
    assert profile.euid_format()["hyphens"] == 2
    assert profile.role_prefixes.to_dict() == {
        "generic": "BG",
        "template": "BX",
        "lineage": "BE",
        "instances": {
            "container": "BC",
            "container/tube": "BT",
            "container/plate": "BP",
            "container/rack": "BR",
            "container/well/fixed-plate-well": "BW",
        },
    }
    assert profile.identity_prefix("audit_log") == "BG"


def test_wet_lab_templates_use_bloom_prefix_taxonomy() -> None:
    profile = _profile()
    coordinates = set()
    for path in (PROJECT_ROOT / "config" / "tapdb_templates" / "bloom").glob("*.json"):
        for template in json.loads(path.read_text())["templates"]:
            coordinate = tuple(template[key] for key in ("category", "type", "subtype"))
            coordinates.add(coordinate)
            assert profile.accepts_template_prefix(
                template["instance_prefix"], coordinate=coordinate
            ), (path, coordinate)
    assert ("data", "service-anomaly", "bloom") in coordinates
    for route, prefix in profile.role_prefixes.instances.items():
        path = tuple(route.split("/"))
        matches = [coord for coord in coordinates if coord[: len(path)] == path]
        assert any(
            prefix in profile.role_prefixes.instance_prefixes(coord)
            for coord in matches
        ), route


def test_local_fixture_never_selects_production_issuer() -> None:
    local = get_db_config(config_path=create_temp_tapdb_config())
    profile = IssuanceProfile.from_mapping(local["issuance_profile"])
    assert profile.site == local["domain_code"] == "Z"
    assert local["owner_repo_name"] == "bloom"
    assert profile.registry_revision == "bloom-z-fixture-1"
    assert profile.role_prefixes == _profile().role_prefixes
    assert local["governance_authorization"]["deployment_environment"] == "test"
    owners = json.loads(Path(local["prefix_ownership_registry_path"]).read_text())
    assert set(owners["ownership"]) == {"Z"}
    assert set(owners["ownership"]["Z"]) == profile.role_prefixes.prefixes()


@pytest.mark.parametrize(
    "stored,expected", [(None, HISTORICAL_SPEC_VERSION), (SPEC_VERSION, SPEC_VERSION)]
)
def test_labware_keeps_the_original_key_and_binding(stored, expected) -> None:
    item = SimpleNamespace(
        euid=object(),
        euid_spec_version=stored,
        name="Labware",
        record_revision=1,
        category="container",
        type="tube",
        subtype="generic",
        version="2.1",
        tenant_id=uuid4(),
        bstatus="active",
    )
    result = identity(item)
    assert result["euid"] is item.euid
    assert result["euid_spec_version"] == expected
    assert result["tenant_id"] == str(item.tenant_id)
