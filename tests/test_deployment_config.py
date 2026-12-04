import json
import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

from health_check import probe

GUNICORN_CONFIG = Path(__file__).resolve().parents[1] / "docker" / "gunicorn.conf.py"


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
