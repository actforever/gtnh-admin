"""从 Flask 到 Docker SDK 的集成测试，只替换 HTTP 传输，不访问真实引擎。"""

import json
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import docker
import gevent
import pytest
from requests import Response

from app import create_app
from gtnh_admin.service import control_service as service
from utils.config import ConfigError, load_config

BASE = "/api/v1/gtnh"
ID = "a" * 64


@pytest.fixture
def engine(monkeypatch, tmp_path):
    monkeypatch.setenv("GTNH_CONTROL_ENABLED", "true")
    monkeypatch.setenv("GTNH_CONTROL_CONTAINER_NAME", "gtnh")
    monkeypatch.setattr(service, "_LOCK_PATH", tmp_path / "test.lock")
    state = SimpleNamespace(
        status="running",
        calls=[],
        name="gtnh",
        exit_code=0,
        signal="",
        delay=None,
        missing=False,
        ignore_stop=False,
        version="1.45",
        fail=None,
    )

    def send(self, request, **kwargs):
        if self.cert:
            state.tls = (request.url, self.verify, self.cert)
        url = urlsplit(request.url)
        path = url.path.removeprefix("/v" + state.version)
        state.calls.append((request.method, path))
        if path == state.delay:
            gevent.sleep(1)
        if path == state.fail:
            raise ConnectionError("private engine detail")
        result = Response()
        result.status_code = 200
        result.url = request.url
        if path == "/version":
            payload = {"ApiVersion": state.version}
        elif path in ("/containers/gtnh/json", f"/containers/{ID}/json"):
            if state.missing:
                result.status_code = 404
                result._content = b'{"message":"No such container: gtnh"}'
                return result
            payload = {
                "Id": ID,
                "Name": "/" + state.name,
                "State": {
                    "Status": state.status,
                    "ExitCode": state.exit_code,
                    "OOMKilled": False,
                },
                "HostConfig": {"AutoRemove": False},
                "Config": {"StopSignal": state.signal, "Env": ["PRIVATE=secret"]},
            }
        else:
            assert request.method == "POST"
            assert not request.body
            if path == f"/containers/{ID}/stop":
                assert url.query == "t=-1"
                if not state.ignore_stop:
                    state.status = "exited"
            else:
                assert path == f"/containers/{ID}/start"
                state.status = "running"
            payload = None
            result.status_code = 204
        result._content = json.dumps(payload).encode()
        return result

    monkeypatch.setattr(docker.APIClient, "send", send)
    monkeypatch.setattr(docker.api.client.config, "load_general_config", lambda: {})
    monkeypatch.setattr(docker.api.client.auth, "load_config", lambda **kwargs: {})
    state.client = create_app().test_client()
    return state


def test_restart_uses_same_id_and_confirms_both_steps(engine):
    result = engine.client.post(BASE + "/restart", headers={"X-Trace-ID": "restart-1"})
    assert result.status_code == 200
    assert result.headers["X-Trace-ID"] == "restart-1"
    assert result.headers["Cache-Control"] == "no-store"
    assert result.json["data"] == {
        "driver": "docker",
        "state": "running",
        "running": True,
    }
    assert engine.calls == [
        ("GET", "/version"),
        ("GET", "/containers/gtnh/json"),
        ("POST", f"/containers/{ID}/stop"),
        ("GET", f"/containers/{ID}/json"),
        ("POST", f"/containers/{ID}/start"),
        ("GET", f"/containers/{ID}/json"),
    ]


@pytest.mark.parametrize(
    ("state", "action"), [("running", "start"), ("exited", "stop")]
)
def test_already_in_target_state_does_not_send_write(engine, state, action):
    engine.status = state
    result = engine.client.post(BASE + "/" + action)
    assert result.json["data"]["state"] == state
    assert all(method == "GET" for method, _ in engine.calls)


@pytest.mark.parametrize(
    ("field", "value", "http", "code"),
    [
        ("name", "other", 404, 1102),
        ("missing", True, 404, 1102),
        ("status", "paused", 409, 1103),
        ("signal", "SIGKILL", 409, 1103),
        ("version", "1.40", 502, 1101),
        ("exit_code", 137, 409, 1103),
        ("ignore_stop", True, 502, 1105),
        ("fail", "/version", 502, 1101),
        ("fail", f"/containers/{ID}/json", 502, 1105),
    ],
)
def test_failed_stop_cannot_start_or_retry(engine, field, value, http, code):
    setattr(engine, field, value)
    result = engine.client.post(BASE + "/restart")
    assert result.status_code == http and result.json["code"] == code
    assert "private engine detail" not in result.text and "secret" not in result.text
    writes = [path for method, path in engine.calls if method == "POST"]
    assert writes in ([], [f"/containers/{ID}/stop"])


@pytest.mark.parametrize(
    ("delay", "http", "code"),
    [("/version", 504, 1104), (f"/containers/{ID}/stop", 502, 1105)],
)
def test_timeout_during_restart_releases_lock(engine, delay, http, code):
    settings = engine.client.application.config["GTNH"]["control"]
    settings["timeout"] = 0.1
    engine.delay = delay
    result = engine.client.post(BASE + "/restart")
    assert result.status_code == http and result.json["code"] == code
    assert ("POST", f"/containers/{ID}/start") not in engine.calls
    engine.delay = None
    assert engine.client.post(BASE + "/start").status_code == 200


def test_inflight_write_rejects_other_writes_but_not_status(engine):
    with service.control_session(
        engine.client.application.config["GTNH"]["control"], write=True
    ):
        assert engine.client.post(BASE + "/stop").status_code == 409
        assert engine.client.get(BASE + "/status").json["data"]["running"]
    assert not any(method == "POST" for method, _ in engine.calls)


def test_routes_never_take_a_target_from_request(engine):
    paths = engine.client.get("/api/v1/openapi.json").json["paths"]
    assert "get" in paths[BASE + "/status"]
    for operation in ("start", "stop", "restart"):
        path = BASE + "/" + operation
        assert "post" in paths[path] and "get" not in paths[path]
        assert engine.client.get(path).status_code == 405
        assert engine.client.post(path + "?container=other").status_code == 400
        assert engine.client.post(path, json={"command": "other"}).status_code == 400
    assert engine.calls == []


def test_control_is_opt_in_and_parent_switch_wins(monkeypatch):
    monkeypatch.setenv("GTNH_CONTROL_TIMEOUT", "invalid")
    client = create_app().test_client()
    assert client.get(BASE + "/status").status_code == 404
    assert BASE + "/status" not in client.get("/api/v1/openapi.json").json["paths"]
    monkeypatch.setenv("GTNH_ENABLED", "false")
    monkeypatch.setenv("GTNH_CONTROL_ENABLED", "true")
    assert create_app().test_client().post(BASE + "/stop").status_code == 404


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DRIVER", "shell"),
        ("ENGINE_URL", "tcp://nas:2375"),
        ("ENGINE_URL", "https://nas:2376"),
        ("TIMEOUT", "0"),
        ("CONTAINER_NAME", ""),
        ("CONTAINER_NAME", "other/name"),
        ("ENABLED", "1"),
    ],
)
def test_invalid_control_configuration_fails_at_startup(monkeypatch, name, value):
    monkeypatch.setenv("GTNH_CONTROL_ENABLED", "true")
    monkeypatch.setenv("GTNH_CONTROL_CONTAINER_NAME", "gtnh")
    monkeypatch.setenv("GTNH_CONTROL_" + name, value)
    with pytest.raises(ConfigError):
        load_config()


def test_remote_engine_uses_verified_client_certificates(engine, monkeypatch, tmp_path):
    for name in ("ca.pem", "cert.pem", "key.pem"):
        (tmp_path / name).touch()
    monkeypatch.setenv("GTNH_CONTROL_ENGINE_URL", "https://engine.test:2376")
    monkeypatch.setenv("GTNH_CONTROL_CERT_DIR", str(tmp_path))
    result = create_app().test_client().get(BASE + "/status")
    assert result.status_code == 200
    url, ca, cert = engine.tls
    assert url.startswith("https://engine.test:2376/")
    assert ca == str(tmp_path / "ca.pem")
    assert cert == (str(tmp_path / "cert.pem"), str(tmp_path / "key.pem"))


def test_second_worker_cannot_acquire_inflight_write_lock(engine):
    with service.control_session(
        engine.client.application.config["GTNH"]["control"], write=True
    ):
        subprocess.run(
            [
                sys.executable,
                "-c",
                """
import portalocker, sys
try:
    with portalocker.Lock(sys.argv[1], mode="a", timeout=0, fail_when_locked=True):
        raise AssertionError("Second worker acquired active lock")
except portalocker.exceptions.AlreadyLocked:
    pass
""",
                str(service._LOCK_PATH),
            ],
            check=True,
            timeout=10,
        )


def test_restart_reports_start_failure_after_successful_stop(engine):
    engine.fail = f"/containers/{ID}/start"
    result = engine.client.post(BASE + "/restart")
    assert result.status_code == 502 and result.json["code"] == 1105
    assert engine.status == "exited"
    assert engine.calls.count(("POST", engine.fail)) == 1
