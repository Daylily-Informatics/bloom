"""Shared pytest runtime/bootstrap helpers for BLOOM integration suites."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import tempfile
import tomllib
from functools import lru_cache
from pathlib import Path

from daylily_tapdb.issuance import IssuanceProfile
from packaging.requirements import Requirement

from bloom_lims.config import (
    DEFAULT_BLOOM_TAPDB_LOCAL_PG_PORT,
    DEFAULT_BLOOM_WEB_PORT,
)

INTEGRATION_TEST_FILES = frozenset(
    {
        "test_admin_auth.py",
        "test_api_v1.py",
        "test_api_auth_rbac.py",
        "test_beta_cross_repo_smoke.py",
        "test_beta_lab.py",
        "test_queue_flow.py",
        "test_gui_endpoints.py",
        "test_route_coverage_gaps_api.py",
        "test_route_coverage_gaps_gui.py",
    }
)

TEST_COGNITO_ENV_DEFAULTS = {
    "BLOOM_AUTH__COGNITO_USER_POOL_ID": "us-west-2_testpool",
    "BLOOM_AUTH__COGNITO_CLIENT_ID": "bloomtestclient",
    "BLOOM_AUTH__COGNITO_DOMAIN": "bloom-test.auth.us-west-2.amazoncognito.com",
    "BLOOM_AUTH__COGNITO_REGION": "us-west-2",
    "BLOOM_AUTH__COGNITO_REDIRECT_URI": f"https://localhost:{DEFAULT_BLOOM_WEB_PORT}/auth/callback",
    "BLOOM_AUTH__COGNITO_LOGOUT_REDIRECT_URI": f"https://localhost:{DEFAULT_BLOOM_WEB_PORT}/",
}

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT_TOML = PROJECT_ROOT / "pyproject.toml"


def tapdb_config_path_needs_bootstrap(path_value: str | None) -> bool:
    """Return True when the configured Bloom TapDB config path should be replaced for tests."""
    if not str(path_value or "").strip():
        return True
    return not Path(path_value).expanduser().is_file()


@lru_cache()
def read_pyproject_dependency_spec(package_name: str) -> str:
    if not PYPROJECT_TOML.exists():
        raise RuntimeError(f"pyproject.toml not found at {PYPROJECT_TOML}")

    payload = tomllib.loads(PYPROJECT_TOML.read_text(encoding="utf-8"))
    dependencies = (
        payload.get("project", {}).get("dependencies", [])
        if isinstance(payload, dict)
        else []
    )
    if not isinstance(dependencies, list):
        raise RuntimeError("pyproject.toml project.dependencies must be a list")

    for entry in dependencies:
        try:
            requirement = Requirement(str(entry))
        except Exception:
            continue
        if requirement.name == package_name:
            specifier = str(requirement.specifier)
            if specifier:
                return specifier
            if requirement.url and "@" in requirement.url:
                return f"=={requirement.url.rsplit('@', 1)[1].strip()}"
            return ""

    raise RuntimeError(f"Dependency {package_name!r} is not declared in pyproject.toml")


def read_pyproject_pinned_version(package_name: str) -> str:
    spec = read_pyproject_dependency_spec(package_name)
    if not spec.startswith("=="):
        raise RuntimeError(
            f"Dependency {package_name!r} is not pinned with an exact version: {spec}"
        )
    return spec.removeprefix("==")


def create_temp_tapdb_config(
    *, local_port: str | None = None, user: str | None = None
) -> Path:
    """Create a deterministic local TapDB namespaced config for tests."""
    resolved_port = str(
        local_port
        or os.environ.get("BLOOM_TAPDB_LOCAL_PG_PORT")
        or DEFAULT_BLOOM_TAPDB_LOCAL_PG_PORT
    ).strip()
    resolved_user = str(user or "bloom_runtime_local").strip()
    runtime_base = Path(tempfile.gettempdir()) / "bloom_tapdb10_tests"
    runtime_base.mkdir(parents=True, exist_ok=True)
    tmp_path = runtime_base / "tapdb-config.yaml"
    # The local profile and both registries refer to the same test-only issuer.
    registry_base = PROJECT_ROOT / "tests" / "support" / "meridian"
    profile = IssuanceProfile.from_mapping(
        json.loads((registry_base / "issuance_profile.json").read_text())
    )
    domain_registry_path = registry_base / "domain_code_registry.json"
    prefix_registry_path = registry_base / "prefix_ownership_registry.json"
    os.environ["TAPDB_DOMAIN_REGISTRY_PATH"] = str(domain_registry_path)
    os.environ["TAPDB_PREFIX_OWNERSHIP_REGISTRY_PATH"] = str(prefix_registry_path)
    os.environ["BLOOM_TAPDB__DOMAIN_REGISTRY_PATH"] = str(domain_registry_path)
    os.environ["BLOOM_TAPDB__PREFIX_OWNERSHIP_REGISTRY_PATH"] = str(
        prefix_registry_path
    )
    tmp_path.write_text(
        "\n".join(
            [
                "meta:",
                "  config_version: 4",
                f"  issuance_profile: {json.dumps(profile.to_dict())}",
                "  governance_authorization: {deployment_environment: test}",
                "  client_id: bloom",
                "  database_name: bloom",
                "  owner_repo_name: bloom",
                f"  domain_registry_path: {domain_registry_path}",
                f"  prefix_ownership_registry_path: {prefix_registry_path}",
                "target:",
                "  engine_type: local",
                "  execution: {processes: 1, workers: 4, total_pool_size: 4}",
                "  host: localhost",
                f'  port: "{resolved_port}"',
                f'  ui_port: "{DEFAULT_BLOOM_WEB_PORT}"',
                f'  user: "{resolved_user}"',
                '  password: ""',
                '  iam_auth: "false"',
                '  tenant_id: ""',
                "  allow_global_claims: true",
                "  operator:",
                '    user: "postgres"',
                '    password: ""',
                '  database: "tapdb_bloom_dev_10_1"',
                '  schema_name: "tapdb_bloom_tests_dev"',
                '  domain_code: "Z"',
                '  cognito_user_pool_id: "us-west-2_testpool"',
                '  support_email: "support@lab.example.invalid"',
                "admin: {db_pool_size: 4, db_max_overflow: 0}",
                "safety:",
                "  safety_tier: local",
                "  destructive_operations: confirm_required",
                "",
            ]
        ),
        encoding="utf-8",
    )
    os.chmod(tmp_path, 0o600)
    return tmp_path


def create_temp_bloom_config(*, tapdb_config_path: Path) -> Path:
    """Create a complete explicit Bloom deployment config for tests."""
    deployment = str(
        os.environ.get("BLOOM_DEPLOYMENT_CODE")
        or os.environ.get("DEPLOYMENT_CODE")
        or os.environ.get("DAYLILY_DEPLOYMENT_CODE")
        or "bloom-tests"
    ).strip()
    config_dir = Path(tempfile.gettempdir()) / f"bloom_config_{secrets.token_hex(8)}"
    config_dir.mkdir(parents=True, exist_ok=True)
    upload_dir = config_dir / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / f"bloom-config-{deployment}.yaml"
    domain_registry_path = Path(os.environ["TAPDB_DOMAIN_REGISTRY_PATH"])
    prefix_registry_path = Path(os.environ["TAPDB_PREFIX_OWNERSHIP_REGISTRY_PATH"])
    config_path.write_text(
        "\n".join(
            [
                "aws:",
                "  profile: bloom-ci",
                "  region: us-west-2",
                "environment: testing",
                "tapdb:",
                "  client_id: bloom",
                "  database_name: bloom",
                "  schema_name: tapdb_bloom_tests_dev",
                "  physical_database: tapdb_bloom_dev_10_1",
                "  owner_repo_name: bloom",
                "  domain_code: Z",
                f"  domain_registry_path: {domain_registry_path}",
                f"  prefix_ownership_registry_path: {prefix_registry_path}",
                "  strict_namespace: true",
                f"  config_path: {tapdb_config_path}",
                f"  local_pg_port: {DEFAULT_BLOOM_TAPDB_LOCAL_PG_PORT}",
                "storage:",
                f"  upload_dir: {upload_dir}",
                "network:",
                "  approved_domain_suffixes: [services.example.invalid]",
                "auth:",
                "  mode: cognito",
                "  cognito_allowed_domains: [staff.example.invalid, services.example.invalid]",
                "  access_admin_domain: staff.example.invalid",
                f"  cognito_transaction_db: {config_path.with_name('pending-login.sqlite')}",
                "  jwt_secret: test-bloom-session-secret-explicit",
                "  cognito_user_pool_id: us-west-2_testpool",
                "  cognito_client_id: bloomtestclient",
                "  cognito_region: us-west-2",
                "  cognito_domain: bloom-test.auth.us-west-2.amazoncognito.com",
                f"  cognito_redirect_uri: https://localhost:{DEFAULT_BLOOM_WEB_PORT}/auth/callback",
                f"  cognito_logout_redirect_uri: https://localhost:{DEFAULT_BLOOM_WEB_PORT}/",
                "deployment:",
                f"  name: {deployment}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    os.chmod(config_path, 0o600)
    return config_path


def ensure_test_runtime_environment() -> Path:
    """Prepare deterministic Bloom config needed for strict app startup in tests."""
    deployment = (
        os.environ.get("BLOOM_DEPLOYMENT_CODE")
        or os.environ.get("DEPLOYMENT_CODE")
        or os.environ.get("DAYLILY_DEPLOYMENT_CODE")
        or "bloom-tests"
    )
    os.environ["BLOOM_DEPLOYMENT_CODE"] = deployment
    os.environ["DEPLOYMENT_CODE"] = deployment
    os.environ["DAYLILY_DEPLOYMENT_CODE"] = deployment
    os.environ["MERIDIAN_ENVIRONMENT"] = "production"
    os.environ["MERIDIAN_SANDBOX_PREFIX"] = ""
    os.environ["MERIDIAN_DOMAIN_CODE"] = "Z"
    os.environ["TAPDB_OWNER_REPO"] = "bloom"
    os.environ["TAPDB_DOMAIN_CODE"] = "Z"
    os.environ["BLOOM_DEWEY_S3_BUCKET_PREFIX"] = "daylily-dewey-"
    os.environ["BLOOM_TAPDB__CLIENT_ID"] = "bloom"
    os.environ["BLOOM_TAPDB__DATABASE_NAME"] = "bloom"
    os.environ["BLOOM_TAPDB__SCHEMA_NAME"] = "tapdb_bloom_tests_dev"
    os.environ["BLOOM_TAPDB__OWNER_REPO_NAME"] = "bloom"
    os.environ["BLOOM_TAPDB__DOMAIN_CODE"] = "Z"
    os.environ["BLOOM_TAPDB__STRICT_NAMESPACE"] = "1"
    os.environ["BLOOM_TAPDB__LOCAL_PG_PORT"] = str(DEFAULT_BLOOM_TAPDB_LOCAL_PG_PORT)

    for key, value in TEST_COGNITO_ENV_DEFAULTS.items():
        os.environ[key] = value

    config_path = create_temp_tapdb_config()
    os.environ["BLOOM_TAPDB__CONFIG_PATH"] = str(config_path)
    os.environ["BLOOM_CONFIG_PATH"] = str(
        create_temp_bloom_config(tapdb_config_path=config_path)
    )

    os.environ.setdefault("ECHO_SQL", "False")
    os.environ["BLOOM_SESSION_SECRET"] = "test-bloom-session-secret-explicit"
    os.environ["BLOOM_DISABLE_RATE_LIMITING"] = "1"
    os.environ["BLOOM_RATE_LIMIT"] = "no"

    from bloom_lims.config import get_settings

    get_settings.cache_clear()
    return config_path


def selected_items_need_local_tapdb(items: list[object]) -> bool:
    """Return True when the selected pytest items include DB-backed API/GUI suites."""
    for item in items:
        path = getattr(item, "fspath", None)
        if path is None:
            continue
        if Path(str(path)).name in INTEGRATION_TEST_FILES:
            return True
    return False


def ensure_local_tapdb_ready() -> None:
    """Prepare the fixture's configured local target through the published CLI."""
    ensure_test_runtime_environment()
    attribution = os.environ["BLOOM_TEST_ATTRIBUTION"]
    receipt = Path(os.environ["BLOOM_CONFIG_PATH"]).with_name("runtime-binding.json")
    command = ["bloom", "--attribution", attribution, "db"]
    # db build includes native role bootstrap, schema apply and template seed.
    # Bind the exact same target with its own native plan receipt.
    for args in (
        ["build", "--target", "local"],
        ["bind-runtime", "--receipt", str(receipt)],
        ["bind-runtime", "--receipt", str(receipt), "--apply"],
    ):
        subprocess.run([*command, *args, "--skip-conda-env-check"], check=True)
