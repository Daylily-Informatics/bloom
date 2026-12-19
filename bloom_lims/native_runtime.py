"""Bloom request transactions over the native TapDB connection and ORM.

The configured database principal retains its provisioned scope. The requested
tenant is separately explicit and is passed to each business operation; it is
never obtained from an EUID, template prefix or deployment name.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from threading import Lock
from uuid import UUID

from daylily_tapdb import TAPDBConnection
from daylily_tapdb.performance import runtime_options
from daylily_tapdb.security_context import Attribution, apply_transaction_context
from sqlalchemy import event
from sqlalchemy.orm import Session

from bloom_lims.config import (
    apply_runtime_environment,
    get_settings,
    get_tapdb_db_config,
)


def _native_bool(value, field):
    if isinstance(value, bool):
        return value
    if value == "true":
        return True
    if value == "false":
        return False
    raise ValueError(f"Native configuration {field} must be an explicit boolean")


_pool_lock = Lock()
_pool: TAPDBConnection | None = None


def _open_connection(cfg, runtime) -> TAPDBConnection:
    options = runtime_options(cfg)
    execution = options.get("execution")
    if execution is None or execution.total_pool_size is None:
        raise ValueError(
            "Bloom requires explicit TapDB target.execution and total_pool_size"
        )
    return TAPDBConnection(
        db_url_prefix="postgresql+psycopg2://",
        db_hostname=f"{cfg['host']}:{cfg['port']}",
        db_hostaddr=cfg.get("hostaddr"),
        db_user=cfg["user"],
        db_pass=cfg.get("password"),
        db_name=cfg["database"],
        schema_name=cfg["schema_name"],
        app_username="bloom",
        pool_size=execution.total_pool_size,
        max_overflow=0,
        **options,
        issuance_profile=cfg["issuance_profile"],
        engine_type=cfg["engine_type"],
        region=cfg["region"],
        iam_auth=_native_bool(cfg["iam_auth"], "iam_auth"),
        secret_arn=cfg.get("secret_arn"),
        domain_code=cfg["domain_code"],
        owner_repo_name=cfg["owner_repo_name"],
        tenant_id=cfg["tenant_id"] or None,
        additional_tenant_ids=tuple(cfg["additional_tenant_ids"]),
        allow_global_rows=cfg["allow_global_claims"],
        config_identity=cfg["config_path"],
        connection_role="runtime",
        aws_profile=runtime.aws_profile,
        sslrootcert=cfg.get("sslrootcert"),
        server_port=int(cfg["server_port"]) if cfg.get("server_port") else None,
    )


def _records_connection(cfg, runtime) -> TAPDBConnection:
    # Share the service pool. Each session binds its own actor.
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = _open_connection(cfg, runtime)
        elif _pool.config_identity != cfg["config_path"]:
            raise RuntimeError(
                "Changing Bloom database configuration requires a process restart"
            )
        return _pool


def close_records_pool() -> None:
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


@contextmanager
def database_session(*, actor: Attribution, tenant_id: UUID, read_only: bool = False):
    """Yield a native session; domain operations explicitly commit their work.

    Request teardown closes unfinished transactions. It never commits pending
    work or changes the runtime principal's tenant allowlist.
    """
    if not isinstance(actor, Attribution):
        raise ValueError("Native Bloom access requires verified actor attribution")
    if not isinstance(tenant_id, UUID):
        raise ValueError("Native Bloom access requires an explicit tenant UUID")
    settings = get_settings()
    runtime = apply_runtime_environment(settings)
    cfg = get_tapdb_db_config()
    permitted = {UUID(value) for value in cfg["additional_tenant_ids"]}
    if cfg["tenant_id"]:
        permitted.add(UUID(str(cfg["tenant_id"])))
    if tenant_id not in permitted:
        raise PermissionError(
            "The requested tenant is outside Bloom's configured native scope"
        )
    if actor.service_identity != "bloom":
        raise ValueError(
            "Bloom transactions require the canonical bloom producer identity"
        )
    connection = _records_connection(cfg, runtime)
    options = {"isolation_level": "REPEATABLE READ"}
    if read_only:
        options["postgresql_readonly"] = True
    session = Session(bind=connection.engine.execution_options(**options))
    session.info.update(
        domain_code=cfg["domain_code"],
        owner_repo_name=cfg["owner_repo_name"],
        tenant_id=tenant_id,
        attribution=actor,
    )

    @event.listens_for(session, "after_begin")
    def install_scope(_session, transaction, sql_connection):
        if transaction.parent is None:
            context = replace(
                connection.transaction_context(),
                actor=actor.actor_subject,
                attribution=actor,
            )
            apply_transaction_context(sql_connection, context, assert_runtime_role=True)

    try:
        yield session
    finally:
        session.close()
