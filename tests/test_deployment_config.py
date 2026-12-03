import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

from health_check import probe

GUNICORN_CONFIG = Path(__file__).resolve().parents[1] / "docker" / "gunicorn.conf.py"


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
