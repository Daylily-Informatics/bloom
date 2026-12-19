"""Resolve the exact portable JDM used in authoring, review and native evaluation."""

import hashlib
import json
from functools import lru_cache
from importlib import metadata, resources

import zen

from .publication import ProviderUnavailable


@lru_cache(maxsize=24)
def load_model(key: str, release: str, profile: str):
    catalog = resources.files(__package__).joinpath("releases")
    registry = json.loads(catalog.joinpath("models.json").read_bytes())
    pin = {"rule_key": key, "release": release, "profile_revision": profile}
    matches = [row for row in registry["models"] if row["rule_pin"] == pin]
    if len(matches) != 1:
        raise ProviderUnavailable(
            "This exact JDM release and decoding profile are not installed"
        )
    spec = matches[0]
    content = catalog.joinpath(release, "pool-index-uniqueness.json").read_bytes()
    if hashlib.sha256(content).hexdigest() != spec["jdm_sha256"]:
        raise ProviderUnavailable(
            "Installed JDM bytes differ from the published model identity"
        )
    if metadata.version("zen-engine") != spec["zen_engine_version"]:
        raise ProviderUnavailable(
            "The installed ZEN engine differs from the decision release"
        )
    return spec, zen.ZenEngine().create_decision(content.decode("utf-8"))
