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
    services = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]
    api, kernel = services["api"], services["kernel"]
    assert api["depends_on"] == ["kernel"]
    assert "APP_KERNEL_HOST" not in kernel["environment"]
    assert api["environment"]["APP_HOST"] == "0.0.0.0"
    assert api["image"] == kernel["image"] == "gtnh-admin:local"
    assert "volumes" not in api and "ports" not in kernel
    assert api["environment"]["APP_KERNEL_HOST"] == "kernel"
    assert not any(k.startswith("GTNH_") for k in api["environment"])
    assert kernel["command"] == ["sh", "/app/deploy/run_kernel.sh"]
    assert "deploy/run_kernel.sh" in (root / "Dockerfile").read_text(encoding="utf8")
    assert "!deploy/run_kernel.sh" in (root / ".dockerignore").read_text()
    assert "-m kernel" in (root / "deploy/run_kernel.sh").read_text(encoding="utf8")
    assert (root / "src/kernel.py").is_file()
    build = api["build"]
    context = (compose.parent / build["context"]).resolve()
    assert context == root
    assert context / build["dockerfile"] == root / "Dockerfile"
    assert (root / "Dockerfile").is_file()
    assert "group_add" not in kernel and not kernel.get("privileged")
    assert api["ports"] == ["0.0.0.0:8000:8000"]
    mounts = {v["target"]: v for v in kernel["volumes"]}
    for mount in mounts.values():
        assert mount["type"] == "bind" and not mount["bind"]["create_host_path"]
    assert mounts["/var/run/docker.sock"]["source"] == "/var/run/docker.sock"
    runtime = mounts["/app/runtime"]
    assert runtime["source"] == "./runtime"
    assert not runtime.get("read_only")
    env = kernel["environment"]
    assert env["GTNH_SNAPSHOT_SERVER_DIR"] == "/gtnh"
    game = mounts["/gtnh"]
    volumes = json.loads(env["GTNH_SERVER_DRIVER_CONFIG_CONTAINER_VOLUMES"])
    assert f"{game['source']}:/gtnh" in volumes


def test_gunicorn_uses_bounded_gevent_workers_without_preloading(monkeypatch):
    monkeypatch.setenv("APP_KERNEL_HOST", "kernel")
    patch_all = Mock()
    monkeypatch.setattr("gevent.monkey.patch_all", patch_all)
    settings = runpy.run_path(str(GUNICORN_CONFIG))
    assert settings["worker_class"] == "gevent"
    assert settings["workers"] == 2
    assert settings["worker_connections"] == 64
    assert settings["preload_app"] is False
    patch_all.assert_not_called()
    monkeypatch.delenv("APP_KERNEL_HOST")
    assert runpy.run_path(str(GUNICORN_CONFIG))["workers"] == 1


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
    monkeypatch.setenv("APP_KERNEL_HOST", "kernel")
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


def test_gateway_uses_kernel_without_local_services(monkeypatch, config_file):
    from api import gateway
    from app import create_app

    monkeypatch.setenv("APP_KERNEL_HOST", "kernel")
    monkeypatch.setenv("GTNH_RCON_PASSWORD", "")
    app = create_app()
    assert "core" not in app.extensions
    assert not (config_file.parent / "runtime" / "gtnh").exists()
    client = app.test_client()
    conn = Mock()
    conn.getresponse.return_value.status = 202
    conn.getresponse.return_value.read.return_value = b'{"code":0}'
    factory = Mock(return_value=conn)
    monkeypatch.setattr(gateway, "HTTPConnection", factory)
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/server/start").status_code == 405
    factory.assert_not_called()
    path = "/api/v1/snapshot/create"
    result = client.post(path, json={"tags": ["x"]}, headers={"X-Trace-ID": "test"})
    assert result.status_code == 202
    assert result.headers["X-Trace-ID"] == "test"
    factory.assert_called_once_with("kernel", 8000, timeout=25)
    assert conn.request.call_args.kwargs["headers"]["X-Trace-ID"] == "test"
    assert json.loads(conn.request.call_args.kwargs["body"]) == {"tags": ["x"]}
    conn.request.reset_mock()
    conn.getresponse.side_effect = TimeoutError()
    assert client.post(path).status_code == 502
    conn.request.assert_called_once()


def test_old_gateway_setting_cannot_start_embedded_kernel(monkeypatch):
    from utils.config import ConfigError, load_config

    monkeypatch.setenv("APP_WORKER_HOST", "worker")
    with pytest.raises(ConfigError, match="APP_KERNEL_HOST"):
        load_config()


def test_core_config(monkeypatch):
    from utils.config import ConfigError, load_config

    monkeypatch.setenv("GTNH_SNAPSHOT_CREATE_TIMEOUT", "17")
    assert load_config()["gtnh"]["snapshot"]["create_timeout"] == 17
    monkeypatch.setenv("GTNH_SNAPSHOT_CREATE_TIMEOUT", "0")
    with pytest.raises(ConfigError):
        load_config()
    monkeypatch.delenv("GTNH_SNAPSHOT_CREATE_TIMEOUT")
    monkeypatch.setenv("APP_KERNEL_HOST", "kernel:8000/path")
    with pytest.raises(ConfigError):
        load_config()


def test_gateway_to_core_over_loopback(app, monkeypatch):
    from http.client import HTTPConnection
    from threading import Thread

    from werkzeug.serving import make_server

    from api import gateway
    from app import create_app
    from utils.trace_context import get_trace_id

    received = []

    def logs(**query):
        received.append((query, get_trace_id()))
        return ["ok"]

    monkeypatch.setattr(app.extensions["core"].control, "logs", logs)
    monkeypatch.setenv("APP_KERNEL_HOST", "127.0.0.1")
    client = create_app().test_client()
    with make_server("127.0.0.1", 0, app) as server:
        server.timeout = 3
        monkeypatch.setattr(
            gateway,
            "HTTPConnection",
            lambda host, port, timeout: HTTPConnection(
                host, server.server_port, timeout=3
            ),
        )
        server_thread = Thread(target=server.handle_request, daemon=True)
        server_thread.start()
        result = client.get(
            "/api/v1/server/logs?lines=2&skip=1",
            headers={"X-Trace-ID": "gateway-test"},
        )
        server_thread.join(timeout=4)
    assert result.status_code == 200
    assert result.json["data"]["lines"] == ["ok"]
    assert received == [({"lines": 2, "skip": 1}, "gateway-test")]
