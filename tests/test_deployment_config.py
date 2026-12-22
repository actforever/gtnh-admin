import json
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from health_check import probe

GUNICORN_CONFIG = Path(__file__).resolve().parents[1] / "deploy" / "gunicorn.conf.py"


def test_compose_builds_from_root_and_shares_gtnh_directory():
    root = GUNICORN_CONFIG.parents[1]
    compose = root / "compose.example.yml"
    service = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"][
        "redstinger"
    ]
    build = service["build"]
    context = (compose.parent / build["context"]).resolve()
    assert context == root
    assert context / build["dockerfile"] == root / "Dockerfile"
    assert (root / "Dockerfile").is_file()
    assert "group_add" not in service and not service.get("privileged")
    assert service["ports"] == ["0.0.0.0:8000:8000"]
    mounts = {v["target"]: v for v in service["volumes"]}
    for mount in mounts.values():
        assert mount["type"] == "bind" and not mount["bind"]["create_host_path"]
    assert mounts["/var/run/docker.sock"]["source"] == "/var/run/docker.sock"
    runtime = mounts["/app/runtime"]
    assert runtime["source"] == "./runtime"
    assert not runtime.get("read_only")
    env = service["environment"]
    assert env["GTNH_SNAPSHOT_SERVER_DIR"] == "/gtnh"
    game = mounts["/gtnh"]
    volumes = json.loads(env["GTNH_CONTROL_DRIVER_CONFIG_CONTAINER_VOLUMES"])
    assert f"{game['source']}:/gtnh" in volumes


def test_gunicorn_uses_bounded_gevent_workers_without_preloading(monkeypatch):
    patch_all = Mock()
    monkeypatch.setattr("gevent.monkey.patch_all", patch_all)
    settings = runpy.run_path(str(GUNICORN_CONFIG))
    assert settings["worker_class"] == "gevent"
    assert settings["workers"] == 2
    assert settings["worker_connections"] == 64
    assert settings["preload_app"] is False
    patch_all.assert_not_called()


@pytest.mark.parametrize(
    ("host", "bind", "probe_host"),
    [
        ("0.0.0.0", "0.0.0.0:9123", "127.0.0.1"),
        ("127.0.0.2", "127.0.0.2:9123", "127.0.0.2"),
        ("::", "[::]:9123", "::1"),
        ("::1", "[::1]:9123", "::1"),
        ("localhost", "localhost:9123", "localhost"),
    ],
)
def test_gunicorn_and_probe_follow_environment(monkeypatch, host, bind, probe_host):
    monkeypatch.setenv("APP_HOST", host)
    monkeypatch.setenv("APP_PORT", "9123")
    settings = runpy.run_path(str(GUNICORN_CONFIG))
    assert settings["bind"] == bind

    connection = Mock()
    connection.getresponse.return_value.status = 200
    connection_factory = Mock(return_value=connection)
    monkeypatch.setattr(probe, "HTTPConnection", connection_factory)
    probe.check_health()
    connection_factory.assert_called_once_with(probe_host, 9123, timeout=3)
    connection.request.assert_called_once_with("GET", "/api/v1/health")
    connection.close.assert_called_once_with()


def test_gunicorn_routes_by_socket_on_same_port(monkeypatch):
    from app import create_app

    monkeypatch.setenv("APP_DOCS_HOST", "127.0.0.2")
    client = create_app().test_client()
    for host, docs in [("127.0.0.1", False), ("127.0.0.2", True)]:
        sock = Mock()
        sock.getsockname.return_value = (host, 8000)
        for path in ("/docs", "/api/v1/openapi.json", "/api/v1/health"):
            result = client.get(path, environ_overrides={"gunicorn.socket": sock})
            assert result.status_code == (
                200 if docs == (path != "/api/v1/health") else 404
            )


def test_gunicorn_docs_binding(monkeypatch):
    monkeypatch.setenv("APP_DOCS_HOST", "::1")
    monkeypatch.setenv("APP_DOCS_PORT", "8001")
    assert runpy.run_path(str(GUNICORN_CONFIG))["bind"] == [
        "127.0.0.1:8000",
        "[::1]:8001",
    ]
    monkeypatch.setenv("APP_DOCS_ENABLED", "false")
    assert runpy.run_path(str(GUNICORN_CONFIG))["bind"] == "127.0.0.1:8000"


def test_werkzeug_entry_uses_app_config_and_keeps_gevent(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("APP_NAME", "werkzeug-test")
    monkeypatch.setenv("APP_HOST", "127.0.0.2")
    monkeypatch.setenv("APP_PORT", "9123")
    patch_all = Mock()
    run_simple = Mock()
    monkeypatch.setattr("gevent.monkey.patch_all", patch_all)
    monkeypatch.setattr("werkzeug.serving.run_simple", run_simple)

    entry = GUNICORN_CONFIG.parent / "run_werkzeug.py"
    runpy.run_path(str(entry), run_name="__main__")

    patch_all.assert_called_once_with()
    application = run_simple.call_args.args[2]
    assert application.name == "werkzeug-test"
    assert application.test_client().get("/api/v1/health").status_code == 200
    run_simple.assert_called_once_with(
        "127.0.0.2",
        9123,
        application,
        threaded=True,
        use_reloader=False,
        use_debugger=False,
    )


def test_probe_closes_connection_on_unhealthy_response(monkeypatch):
    connection = Mock()
    connection.getresponse.return_value.status = 503
    monkeypatch.setattr(probe, "HTTPConnection", Mock(return_value=connection))
    with pytest.raises(RuntimeError):
        probe.check_health()
    connection.close.assert_called_once_with()


def test_probe_closes_connection_on_request_failure(monkeypatch):
    connection = Mock()
    connection.request.side_effect = OSError("connection unavailable")
    monkeypatch.setattr(probe, "HTTPConnection", Mock(return_value=connection))
    with pytest.raises(OSError, match="connection unavailable"):
        probe.check_health()
    connection.close.assert_called_once_with()


@pytest.mark.parametrize("use_environment", [False, True])
def test_disabled_health_module_does_not_run_docker_probe(
    config_file, monkeypatch, use_environment
):
    if use_environment:
        monkeypatch.setenv("HEALTH_CHECK_ENABLED", "false")
    else:
        document = {
            "app": {"name": "probe-test", "host": "127.0.0.1", "port": 8000},
            "health_check": {"enabled": False},
            "gtnh": {"enabled": False},
        }
        config_file.write_text(json.dumps(document), encoding="utf-8")
        monkeypatch.delenv("HEALTH_CHECK_ENABLED", raising=False)
    connection_factory = Mock()
    monkeypatch.setattr(probe, "HTTPConnection", connection_factory)
    with pytest.raises(RuntimeError, match="--no-healthcheck"):
        probe.check_health()
    connection_factory.assert_not_called()
