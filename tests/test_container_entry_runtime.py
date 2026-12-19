from __future__ import annotations

from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from cli_core_yo import runtime as cli_runtime
from daylily_tapdb.cli import context as tapdb_context

import bloom_lims.config as bloom_config


def test_container_entry_initializes_cli_runtime(monkeypatch, tmp_path):
    import bloom_lims.container_entry as entry

    config_path = tmp_path / "bloom.yaml"
    config_path.write_text("application: {}\n", encoding="utf-8")
    monkeypatch.setenv("BLOOM_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("PORT", "8912")
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.setenv("DEPLOYMENT_CODE", "inf9")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg" / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg" / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg" / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg" / "cache"))

    observed: dict[str, object] = {}

    select_settings = cli_runtime.service_settings

    def record_settings(spec, *, config):
        settings = select_settings(spec, config=config)
        observed["config_path"] = settings.config.path
        return settings

    def fake_start(**kwargs: object) -> None:
        observed["kwargs"] = kwargs

    monkeypatch.setattr(cli_runtime, "service_settings", record_settings)
    monkeypatch.setattr(entry, "_start_server", fake_start)
    monkeypatch.setattr(
        entry,
        "_initialize_tapdb_context",
        lambda: observed.update({"tapdb_context_initialized": True}),
    )
    monkeypatch.setattr(
        entry,
        "_verify_existing_tapdb",
        lambda: observed.update({"tapdb_existing_verified": True}),
    )
    entry.main()

    assert observed["config_path"] == config_path
    assert observed["tapdb_context_initialized"] is True
    assert observed["tapdb_existing_verified"] is True
    assert observed["kwargs"] == {
        "port": 8912,
        "host": "0.0.0.0",
        "reload": False,
        "background": False,
        "ssl": False,
        "cert": None,
        "key": None,
    }


@pytest.mark.parametrize("fail_at", [None, "config", "startup", "exit"])
def test_container_runs_uvicorn_in_process_after_validation(
    monkeypatch, tmp_path, fail_at
):
    import typer

    import bloom_lims.container_entry as entry
    from bloom_lims.cli import server

    config = tmp_path / "bloom.yaml"
    config.write_text("application: {}\n", encoding="utf-8")
    monkeypatch.setenv("BLOOM_CONFIG_PATH", str(config))
    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setenv("PORT", "8912")
    monkeypatch.setenv("UVICORN_WORKERS", "3")
    for key in (
        "BLOOM_RUNTIME__HOST",
        "BLOOM_RUNTIME__PORT",
        "BLOOM_HOST",
        "BLOOM_PORT",
    ):
        monkeypatch.delenv(key, raising=False)
    events = []
    monkeypatch.setattr(
        entry, "_initialize_tapdb_context", lambda: events.append("tapdb")
    )
    monkeypatch.setattr(
        entry, "_verify_existing_tapdb", lambda: events.append("templates")
    )
    monkeypatch.setattr(server, "_state_dir", lambda: tmp_path)
    monkeypatch.setattr(
        server,
        "get_settings",
        lambda: SimpleNamespace(auth=SimpleNamespace(mode="broker")),
    )
    monkeypatch.setattr(
        server, "apply_runtime_environment", lambda _: events.append("environment")
    )
    monkeypatch.setattr(bloom_config, "get_user_config_path", lambda: config)

    def read_config():
        events.append("config")
        if fail_at == "config":
            raise ValueError("missing runtime config")

    process = Mock(wraps=server.os)
    process.environ = server.os.environ.copy()
    process.execve = Mock()
    process.chdir = lambda cwd: events.append(cwd)
    # Exercise Uvicorn's real option and worker parsing without opening a socket.
    run = Mock(
        side_effect={"startup": OSError("cannot start"), "exit": SystemExit(3)}.get(
            fail_at
        )
    )
    monkeypatch.setattr(import_module("uvicorn.main"), "run", run)
    monkeypatch.setattr(server, "os", process)
    monkeypatch.setattr(server, "get_tapdb_db_config", read_config)
    monkeypatch.setattr(server, "subprocess", Mock())
    if fail_at == "config":
        with pytest.raises(typer.Exit):
            entry.main()
        run.assert_not_called()
        assert events == ["tapdb", "templates", "environment", "config"]
    else:
        if fail_at == "startup":
            with pytest.raises(OSError, match="cannot start"):
                entry.main()
            assert not server._runtime_meta_file().exists()
        elif fail_at == "exit":
            with pytest.raises(SystemExit) as error:
                entry.main()
            assert error.value.code == 3
            assert not server._runtime_meta_file().exists()
        else:
            entry.main()
        assert events == [
            "tapdb",
            "templates",
            "environment",
            "config",
            server.PROJECT_ROOT,
        ]
        run.assert_called_once()
        assert run.call_args.args == ("main:app",)
        assert run.call_args.kwargs["host"] == "127.0.0.1"
        assert run.call_args.kwargs["port"] == 8912
        assert run.call_args.kwargs["workers"] == 3
        assert process.environ["BLOOM_CONFIG_PATH"] == str(config)
        assert process.environ["PYTHONUNBUFFERED"] == "1"
    process.execve.assert_not_called()
    server.subprocess.run.assert_not_called()
    server.subprocess.Popen.assert_not_called()


def test_container_entry_sets_exact_tapdb_cli_context(monkeypatch, tmp_path):
    import bloom_lims.container_entry as entry

    config_path = tmp_path / "tapdb.yaml"
    config_path.write_text("meta: {}\n", encoding="utf-8")
    observed: dict[str, object] = {}

    monkeypatch.setattr(bloom_config, "get_settings", lambda: object())
    monkeypatch.setattr(
        bloom_config,
        "apply_runtime_environment",
        lambda _settings: SimpleNamespace(
            client_id="bloom",
            database_name="bloom-day",
            config_path=str(config_path),
        ),
    )
    monkeypatch.setattr(
        tapdb_context,
        "set_cli_context",
        lambda **kwargs: observed.update(kwargs),
    )

    entry._initialize_tapdb_context()

    assert observed == {
        "client_id": "bloom",
        "database_name": "bloom-day",
        "config_path": config_path,
    }


def test_container_entry_verifies_released_templates_without_seeding(monkeypatch):
    import daylily_tapdb
    from daylily_tapdb import issuance
    from daylily_tapdb.templates import loader

    import bloom_lims.container_entry as entry
    import bloom_lims.native_runtime as native_runtime

    observed: dict[str, object] = {}
    tenant = uuid4()
    monkeypatch.setattr(
        bloom_config,
        "get_tapdb_db_config",
        lambda: {"tenant_id": str(tenant), "domain_code": "Z"},
    )
    monkeypatch.setattr(
        issuance,
        "profile_from_config",
        lambda cfg: SimpleNamespace(instance_prefix=lambda role: role),
    )

    def database_session(*, actor, tenant_id):
        observed.update(actor=actor.actor_subject, tenant=tenant_id)
        return nullcontext(object())

    monkeypatch.setattr(native_runtime, "database_session", database_session)
    monkeypatch.setattr(
        loader,
        "load_template_configs",
        lambda _root: [
            {
                "category": "material",
                "type": "specimen",
                "subtype": "blood-whole",
                "version": "1.0",
                "instance_prefix": "persisted-prefix",
            }
        ],
    )
    monkeypatch.setattr(
        daylily_tapdb,
        "require_seeded_templates",
        lambda session, requirements, **kwargs: observed.update(
            {"session": session, "requirements": requirements, **kwargs}
        ),
    )

    entry._verify_existing_tapdb()

    assert observed["actor"] == "bloom-startup"
    assert observed["tenant"] == tenant
    assert observed["domain_code"] == "Z"
    assert observed["app_name"] == "Bloom"
    assert (
        "material/specimen/blood-whole/1.0/",
        "PERSISTED-PREFIX",
    ) in observed["requirements"]
    assert ("reference/external_identifier/tapdb_object/3.0/", "XRF") in observed[
        "requirements"
    ]
    assert len(observed["requirements"]) == 4
