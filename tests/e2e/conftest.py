from __future__ import annotations

import os

import pytest


@pytest.fixture(scope="session")
def base_url() -> str:
    return os.environ["BLOOM_BASE_URL"].rstrip("/")


@pytest.fixture(scope="session")
def e2e_credentials():
    email = os.environ["E2E_USER_EMAIL"].strip()
    password = os.environ["E2E_USER_PASSWORD"]
    if not email or not password:
        raise RuntimeError("Bloom browser tests require a provisioned test account")
    return email, password


@pytest.fixture(scope="session")
def e2e_email(e2e_credentials) -> str:
    return e2e_credentials[0]


@pytest.fixture(scope="session")
def e2e_password(e2e_credentials) -> str:
    return e2e_credentials[1]
