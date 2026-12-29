import json
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from health_check import probe

ROOT = Path(__file__).resolve().parents[1]


def test_compose_builds_from_root_and_shares_gtnh_directory():
    root = ROOT
    compose = root / "compose.example.yml"
    services = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]
    assert set(services) == {"kernel"}
    kernel = services["kernel"]
    assert kernel["image"] == "gtnh-admin:local"
    assert "APP_KERNEL_HOST" not in kernel["environment"]
    assert kernel["environment"]["APP_HOST"] == "0.0.0.0"
    assert kernel["environment"]["APP_DOCS_ENABLED"] is True
    dockerfile = (root / "Dockerfile").read_text(encoding="utf8")
    assert 'CMD ["sh", "/app/deploy/run_kernel.sh"]' in dockerfile
    assert "!deploy/run_kernel.sh" in (root / ".dockerignore").read_text()
    assert "src/app.py" in (root / "deploy/run_kernel.sh").read_text(encoding="utf8")
    build = kernel["build"]
    context = (compose.parent / build["context"]).resolve()
    assert context == root
    assert context / build["dockerfile"] == root / "Dockerfile"
    assert (root / "Dockerfile").is_file()
    assert "group_add" not in kernel and not kernel.get("privileged")
    assert kernel["ports"] == ["0.0.0.0:8000:8000"]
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


def test_serve_stops_when_kernel_task_exits(app):
    import gevent

    from app import serve

    core = app.extensions["core"]
    app.config["APP_PORT"] = 0
    core.loop = gevent.spawn(lambda: None)
    core.listener_task = gevent.spawn(gevent.sleep, 10)
    core.timer_task = gevent.spawn(gevent.sleep, 10)
    with gevent.Timeout(3), pytest.raises(RuntimeError, match="意外退出"):
        serve(app)
    assert core.listener_task.dead and core.timer_task.dead


@pytest.mark.parametrize(
    ("host", "probe_host"),
    [
        ("0.0.0.0", "127.0.0.1"),
        ("127.0.0.2", "127.0.0.2"),
        ("::", "::1"),
        ("::1", "::1"),
        ("localhost", "localhost"),
    ],
)
def test_app_and_probe_follow_environment(monkeypatch, host, probe_host):
    monkeypatch.setenv("APP_HOST", host)
    monkeypatch.setenv("APP_PORT", "9123")
    from app import create_app

    settings = create_app().config
    assert (settings["APP_HOST"], settings["APP_PORT"]) == (host, 9123)

    connection = Mock()
    connection.getresponse.return_value.status = 200
    connection_factory = Mock(return_value=connection)
    monkeypatch.setattr(probe, "HTTPConnection", connection_factory)
    probe.check_health()
    connection_factory.assert_called_once_with(probe_host, 9123, timeout=3)
    connection.request.assert_called_once_with("GET", "/api/v1/health")
    connection.close.assert_called_once_with()


def test_docs_routes_by_listener_marker(monkeypatch):
    from app import create_app

    monkeypatch.setenv("APP_DOCS_HOST", "127.0.0.2")
    client = create_app().test_client()
    for docs in (False, True):
        for path in ("/docs", "/api/v1/openapi.json", "/api/v1/health"):
            result = client.get(path, environ_overrides={"gtnh-admin.docs": docs})
            assert result.status_code == (
                200 if docs == (path != "/api/v1/health") else 404
            )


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

    entry = ROOT / "deploy" / "run_werkzeug.py"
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


@pytest.mark.parametrize("key", ["APP_KERNEL_HOST", "APP_WORKER_HOST"])
def test_removed_gateway_setting(monkeypatch, key):
    from utils.config import ConfigError, load_config

    monkeypatch.setenv(key, "kernel")
    with pytest.raises(ConfigError, match=key):
        load_config()


def test_core_config(monkeypatch):
    from utils.config import ConfigError, load_config

    monkeypatch.setenv("GTNH_SNAPSHOT_CREATE_TIMEOUT", "17")
    assert load_config()["gtnh"]["snapshot"]["create_timeout"] == 17
    monkeypatch.setenv("GTNH_SNAPSHOT_CREATE_TIMEOUT", "0")
    with pytest.raises(ConfigError):
        load_config()


def test_request_reaches_local_kernel(app, monkeypatch):
    from utils.trace_context import get_trace_id

    received = []

    def logs(**query):
        received.append((query, get_trace_id()))
        return ["ok"]

    monkeypatch.setattr(app.extensions["core"].control, "logs", logs)
    result = app.test_client().get(
        "/api/v1/server/logs?lines=2&skip=1",
        headers={"X-Trace-ID": "kernel-test"},
    )
    assert result.status_code == 200
    assert result.json["data"]["lines"] == ["ok"]
    assert received == [({"lines": 2, "skip": 1}, "kernel-test")]
