"""Flask + 真实 Docker SDK 集成测试，只替换 HTTP 传输，不接触真实 Engine。"""

import json
import os
import re
import subprocess
import sys
import time
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

import docker
import gevent
import portalocker
import pytest
import yaml
from gevent.event import Event
from requests import Response

import model
from app import create_app
from service import control_service as service
from utils import runtime
from utils.config import ConfigError, load_config

BASE = "/api/v1/server"
PREFIX = "GTNH_SERVER_DRIVER_CONFIG_"


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setenv(PREFIX + "CONTAINER_CONTAINER_NAME", "gtnh-admin")
    state = SimpleNamespace(
        calls=[],
        replies={},
        exists=False,
        status="running",
        exit_code=0,
        oom=False,
        signal="",
        labels={},
        id="a" * 64,
        created=0,
        created_body=None,
        fail=None,
        delay=None,
        gate=Event(),
        entered=Event(),
        image_missing=False,
        version="1.45",
        start_state="running",
        started_at="2026-12-18T07:34:40Z",
        auto_remove=False,
        name="gtnh-admin",
        lookup_name="gtnh-admin",
    )

    def send(self, request, **kwargs):
        url = urlsplit(request.url)
        path = unquote(url.path).removeprefix("/v" + state.version)
        state.calls.append((request.method, path, parse_qs(url.query)))
        if path == state.delay:
            state.entered.set()
            state.gate.wait()
        if path == state.fail:
            raise ConnectionError("private engine detail")
        result = Response()
        result.url = request.url
        result.status_code = 200
        payload = {}
        if (request.method, path) in state.replies:
            result.status_code, message = state.replies[request.method, path]
            payload = {"message": message}
        elif path == "/version":
            payload = {"ApiVersion": state.version}
        elif path == "/info":
            payload = {
                "ServerVersion": "27.0",
                "OSType": "linux",
                "Architecture": "x86_64",
                "NCPU": 4,
                "MemTotal": 1024,
                "Name": "private-host",
                "RegistryConfig": {"password": "secret"},
            }
        elif path == "/images/gtnh:local/json":
            if state.image_missing:
                result.status_code = 404
                payload = {"message": "No such image: gtnh:local"}
            else:
                payload = {
                    "Id": "sha256:" + "b" * 64,
                    "Config": {"StopSignal": state.signal},
                }
        elif path == "/containers/create":
            assert request.method == "POST"
            assert parse_qs(url.query)["name"] == [state.lookup_name]
            state.created_body = json.loads(request.body)
            assert state.created_body["Image"] == "sha256:" + "b" * 64
            state.labels = state.created_body.get("Labels") or {}
            state.created += 1
            state.id = str(state.created) * 64
            state.status, state.exists = "created", True
            result.status_code = 201
            payload = {"Id": state.id}
        elif path.endswith("/json") and path.startswith("/containers/"):
            if not state.exists or path not in (
                f"/containers/{state.lookup_name}/json",
                f"/containers/{state.id}/json",
            ):
                result.status_code = 404
                payload = {"message": "No such container"}
            else:
                payload = {
                    "Id": state.id,
                    "Name": "/" + state.name,
                    "State": {
                        "Status": state.status,
                        "StartedAt": state.started_at,
                        "ExitCode": state.exit_code,
                        "OOMKilled": state.oom,
                    },
                    "Config": {
                        "Labels": state.labels,
                        "StopSignal": state.signal,
                        "Env": ["SECRET=secret"],
                    },
                    "HostConfig": {"AutoRemove": state.auto_remove},
                }
        elif path == f"/containers/{state.id}":
            assert request.method == "DELETE"
            assert parse_qs(url.query) == {
                "v": ["False"],
                "force": ["False"],
                "link": ["False"],
            }
            state.exists = False
            result.status_code = 204
        elif path == f"/containers/{state.id}/start":
            assert request.method == "POST"
            state.status = state.start_state
            result.status_code = 204
        elif path == f"/containers/{state.id}/stop":
            assert request.method == "POST"
            # 不覆盖 Docker 的停止等待时间，尤其不能发送 t=-1 无限等待。
            assert parse_qs(url.query) == {}
            state.status = "exited"
            result.status_code = 204
        else:
            raise AssertionError((request.method, path))
        result._content = json.dumps(payload).encode()
        return result

    monkeypatch.setattr(docker.APIClient, "send", send)
    monkeypatch.setattr(docker.api.client.config, "load_general_config", lambda: {})
    monkeypatch.setattr(docker.api.client.auth, "load_config", lambda **kwargs: {})
    state.app = create_app()
    state.app.extensions["core"].lifecycle.record(
        "2026-12-18T07:36:28.528247599Z", "started"
    )
    state.client = state.app.test_client()
    state.control = state.app.extensions["core"].control
    assert state.calls == []  # 初始化只创建本地工作区，不访问 Engine。
    yield state
    state.gate.set()
    if state.control.task is not None:
        state.control.task.join(timeout=2)


def existing(engine, status="running"):
    engine.exists = True
    engine.status = status


def finish(engine, action):
    result = engine.client.post(BASE + "/" + action, headers={"X-Trace-ID": "op-1"})
    assert result.status_code == 202
    assert result.json["data"]["accepted"]
    assert result.json["message"] in {
        "正在启动服务",
        "正在停止服务",
        "服务正在停止",
        "正在重启服务",
    }
    assert "message" not in result.json["data"]
    assert result.headers["X-Trace-ID"] == "op-1"
    assert result.headers["Cache-Control"] == "no-store"
    engine.control.task.join(timeout=2)
    assert engine.control.task.ready()
    return engine.control.task.value


def writes(engine):
    return [(method, path) for method, path, _ in engine.calls if method != "GET"]


def test_default_java_command_without_jvm_settings(engine, config_file):
    doc = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    container = doc["gtnh"]["server"]["driver"]["config"]["container"]
    del container["jvm"], container["proxychains"]
    config_file.write_text(yaml.safe_dump(doc), encoding="utf-8")
    assert create_app().test_client().post(BASE + "/validate").status_code == 200
    assert engine.created_body["Entrypoint"] == ["java"]
    assert engine.created_body["Cmd"] == [
        "-Xms12G",
        "-Xmx12G",
        "-Dfml.readTimeout=180",
        "@java9args.txt",
        "-jar",
        "lwjgl3ify-forgePatches.jar",
        "nogui",
    ]


@pytest.mark.parametrize("binary", ["proxychains", "/usr/local/bin/proxychains4"])
def test_proxychains_binary_from_yaml(engine, config_file, binary):
    doc = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    doc["gtnh"]["server"]["driver"]["config"]["container"]["proxychains"] = binary
    config_file.write_text(yaml.safe_dump(doc), encoding="utf-8")
    assert create_app().test_client().post(BASE + "/validate").status_code == 200
    assert engine.created_body["Entrypoint"] == [
        binary,
        "-f",
        "/etc/proxychains.conf",
        "java",
    ]


@pytest.mark.parametrize(
    "value,expected",
    [
        ("TRUE", ["proxychains4", "-f", "/etc/proxychains.conf", "java"]),
        ("false", ["java"]),
        (
            "/opt/bin/ProxyChains",
            ["/opt/bin/ProxyChains", "-f", "/etc/proxychains.conf", "java"],
        ),
    ],
)
def test_proxychains_and_heap_environment(engine, monkeypatch, value, expected):
    monkeypatch.setenv(PREFIX + "CONTAINER_JVM_XMS", "512M")
    monkeypatch.setenv(PREFIX + "CONTAINER_JVM_XMX", "2G")
    monkeypatch.setenv(PREFIX + "CONTAINER_PROXYCHAINS", value)
    assert create_app().test_client().post(BASE + "/validate").status_code == 200
    assert engine.created_body["Entrypoint"] == expected
    assert engine.created_body["Cmd"][:2] == ["-Xms512M", "-Xmx2G"]


def test_start_creates_with_compose_options_without_pulling(engine):
    options = engine.control.driver_config["container"]
    options.update(
        ports=["127.0.0.1:25565:25565", "25566:25565/udp"],
        volumes=["/srv/gtnh:/server:rw", "gtnh-cache:/cache:ro"],
        environment={"EULA": "true"},
    )
    response = engine.client.post(BASE + "/start")
    assert response.status_code == 202
    assert response.json["data"]["in_progress"] is True
    assert writes(engine) == [("POST", "/containers/create")]
    assert engine.status == "created"
    engine.control.task.join(timeout=2)
    assert engine.control.task.value["status"] == "succeeded"
    body = engine.created_body
    assert body["Env"] == ["EULA=true"]
    assert body["HostConfig"]["NetworkMode"] == "bridge"
    assert body["HostConfig"]["Binds"] == options["volumes"]
    assert body["HostConfig"]["PortBindings"]["25565/tcp"] == [
        {"HostIp": "127.0.0.1", "HostPort": "25565"}
    ]
    assert body["HostConfig"].get("AutoRemove", False) is False
    assert not any(
        "pull" in path or path == "/images/create" for _, path, _ in engine.calls
    )


def test_host_network_reaches_engine(engine):
    engine.control.driver_config["container"].update(network_mode="host", ports=[])
    assert finish(engine, "start")["status"] == "succeeded"
    assert engine.created_body["HostConfig"]["NetworkMode"] == "host"


def test_stop_keeps_container(engine):
    existing(engine)
    old_id = engine.id
    assert finish(engine, "stop")["status"] == "succeeded"
    assert writes(engine) == [
        ("POST", f"/containers/{old_id}/stop"),
    ]
    snapshot = engine.client.get(BASE + "/status").json["data"]
    assert snapshot["state"] == "stopped" and snapshot["running"] is False
    assert snapshot["ready"] is False
    assert set(snapshot) == {"state", "running", "ready", "checked_at"}


def test_restart_reuses_container(engine):
    existing(engine)
    old_id = engine.id
    operation = finish(engine, "restart")
    assert operation["status"] == "succeeded" and engine.id == old_id
    assert writes(engine) == [
        ("POST", f"/containers/{old_id}/stop"),
        ("POST", f"/containers/{old_id}/start"),
    ]


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_operations_do_not_query_state_after_commands(engine, action):
    if action != "start":
        existing(engine)
    assert finish(engine, action) == {"status": "succeeded"}
    command = "stop" if action == "stop" else "start"
    assert engine.calls[-1][:2] == ("POST", f"/containers/{engine.id}/{command}")


def test_start_result_is_not_a_running_state_snapshot(engine):
    engine.start_state = "exited"
    assert finish(engine, "start") == {"status": "succeeded"}
    assert engine.client.get(BASE + "/status").json["data"]["state"] == "stopped"


@pytest.mark.parametrize("action", ["status", "stop"])
def test_missing_service_is_stopped_without_creation(engine, action):
    engine.image_missing = True
    for _ in range(2):
        result = engine.client.open(
            BASE + "/" + action, method="GET" if action == "status" else "POST"
        )
        assert result.status_code == 200
        assert result.json["data"]["state"] == "stopped"
    assert writes(engine) == []
    assert not engine.exists and engine.control.task is None


def test_validate_creates_once_without_starting(engine):
    for _ in range(2):
        result = engine.client.post(BASE + "/validate")
        assert result.status_code == 200
        assert result.json == {"code": 0, "message": "服务资源已准备", "data": None}
    assert writes(engine) == [("POST", "/containers/create")]
    assert engine.status == "created"
    assert engine.control.task is None


def test_maintenance_and_info_do_not_create(engine):
    from service.maintenance import maintenance_lock

    assert engine.control.maintenance_service_state() == "stopped"
    assert engine.client.get(BASE + "/info").status_code == 200
    with maintenance_lock(engine.control.workspace):
        assert engine.client.get(BASE + "/status").status_code == 200
        assert engine.client.post(BASE + "/validate").json["code"] == 1103
    assert writes(engine) == []


@pytest.mark.parametrize("action", ["start", "stop"])
def test_already_in_target_state_does_not_write(engine, action):
    existing(engine, "running" if action == "start" else "exited")
    expected_message = "服务已经启动" if action == "start" else "服务已经停止"
    for _ in range(2):
        result = engine.client.post(BASE + "/" + action)
        assert result.status_code == 200
        assert result.json == {
            "code": 0,
            "message": expected_message,
            "data": {
                "accepted": False,
                "in_progress": False,
                "state": "started" if action == "start" else "stopped",
            },
        }
        assert result.headers["Cache-Control"] == "no-store"
    assert writes(engine) == []
    assert engine.control.task is None
    assert not (engine.control.workspace / "operation.json").exists()
    assert not (engine.control.workspace / "operation.lock").exists()


def test_start_reports_starting_without_exposing_rcon(engine, monkeypatch):
    existing(engine)

    engine.started_at = "2026-12-18T07:40:00Z"
    result = engine.client.post(BASE + "/start")
    assert result.status_code == 202
    assert result.json["data"] == {
        "accepted": False,
        "in_progress": True,
        "state": "starting",
    }
    assert result.json["message"] == "服务正在启动"
    assert "RCON" not in result.json["message"]


def test_stop_reports_stopping_without_exposing_rcon(engine, monkeypatch):
    existing(engine)

    engine.started_at = "2026-12-18T07:40:00Z"
    result = engine.client.post(BASE + "/stop")
    assert result.status_code == 202
    data = result.json["data"]
    assert data.pop("operation_id")
    assert data == {
        "accepted": True,
        "in_progress": True,
        "state": "stopping",
    }
    assert result.json["message"] == "服务正在停止"
    assert "RCON" not in result.json["message"]
    engine.control.task.join(timeout=2)


@pytest.mark.parametrize("status", ["created", "exited"])
def test_stop_reports_existing_stopped_container_without_removal(engine, status):
    existing(engine, status=status)
    result = engine.client.post(BASE + "/stop")
    assert result.status_code == 200
    assert result.json["message"] == "服务已经停止"
    assert result.json["data"] == {
        "accepted": False,
        "in_progress": False,
        "state": "stopped",
    }
    assert writes(engine) == []


@pytest.mark.parametrize("status", ["created", "exited"])
def test_start_reuses_existing_stopped_container(engine, status):
    existing(engine, status=status)
    old_id = engine.id
    assert finish(engine, "start")["status"] == "succeeded"
    assert writes(engine) == [
        ("POST", f"/containers/{old_id}/start"),
    ]


@pytest.mark.parametrize(
    ("action", "initial_state"),
    [("stop", "running"), ("restart", "exited"), ("restart", "running")],
)
@pytest.mark.parametrize("exit_code,oom", [(1, False), (137, True)])
def test_stop_restart_do_not_depend_on_exit_reason(
    engine, action, initial_state, exit_code, oom
):
    existing(engine, status=initial_state)
    engine.exit_code, engine.oom = exit_code, oom
    old_id = engine.id
    assert finish(engine, action)["status"] == "succeeded"
    expected = []
    if initial_state == "running":
        expected.append(("POST", f"/containers/{old_id}/stop"))
    if action == "restart":
        expected.append(("POST", f"/containers/{old_id}/start"))
    assert writes(engine) == expected
    assert engine.exists and engine.id == old_id


@pytest.mark.parametrize("field,value", [("signal", "SIGKILL"), ("auto_remove", True)])
@pytest.mark.parametrize("action", ["start", "restart"])
def test_unsafe_existing_container_cannot_be_started(engine, field, value, action):
    existing(engine, "exited")
    setattr(engine, field, value)
    assert finish(engine, action)["error"] == "ControlConflict"
    assert writes(engine) == []


@pytest.mark.parametrize("status", ["created", "exited"])
@pytest.mark.parametrize("field,value", [("signal", "SIGKILL"), ("auto_remove", True)])
def test_stopped_container_stop_does_not_require_stop_configuration(
    engine, status, field, value
):
    existing(engine, status=status)
    setattr(engine, field, value)
    result = engine.client.post(BASE + "/stop")
    assert result.status_code == 200
    assert result.json["message"] == "服务已经停止"
    assert writes(engine) == []


@pytest.mark.parametrize("status", ["paused"])
def test_start_conflicting_state_is_rejected_before_scheduling(engine, status):
    existing(engine, status=status)
    result = engine.client.post(BASE + "/start")
    assert result.status_code == 200 and result.json["code"] == 1103
    assert engine.control.task is None and writes(engine) == []
    assert not (engine.control.workspace / "operation.json").exists()


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
@pytest.mark.parametrize("failure", ["connection", "timeout"])
def test_preflight_failure_does_not_accept_a_task(engine, action, failure):
    if action != "start":
        existing(engine)
    path = "/containers/gtnh-admin/json"
    if failure == "connection":
        engine.fail = path
    else:
        engine.delay = path
        engine.control.engine_timeout = 0.02
    result = engine.client.post(BASE + "/" + action)
    assert result.status_code == 200
    assert result.json["code"] == (1101 if failure == "connection" else 1104)
    assert "private" not in result.text
    assert engine.control.task is None and writes(engine) == []
    assert not (engine.control.workspace / "operation.json").exists()
    assert not (engine.control.workspace / "operation.lock").exists()
    engine.fail = engine.delay = None
    assert finish(engine, action)["status"] == "succeeded"


def test_preflight_does_not_block_other_workers(engine):
    engine.delay = "/containers/gtnh-admin/json"
    first_request = gevent.spawn(engine.client.post, BASE + "/start")
    other = create_app()
    try:
        assert engine.entered.wait(timeout=1)
        assert not first_request.ready() and writes(engine) == []
        engine.delay = None
        with gevent.Timeout(0.5):
            result = other.test_client().post(BASE + "/start")
            assert other.test_client().get("/api/v1/health").status_code == 200
        assert result.status_code == 202 and result.json["data"]["accepted"]
        other.extensions["core"].control.task.join(timeout=2)
        assert engine.created == 1 and not first_request.ready()
    finally:
        engine.gate.set()
        result = first_request.get(timeout=2)
    assert result.status_code == 200 and result.json["message"] == "服务已经启动"
    assert engine.control.task is None
    assert not (engine.control.workspace / "operation.lock").exists()


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_background_task_rechecks_exact_name_after_preflight(engine, action):
    existing(engine, "exited" if action == "start" else "running")
    result = engine.client.post(BASE + "/" + action)
    assert result.status_code == 202 and writes(engine) == []
    engine.exists = True
    engine.name = "different-container"
    engine.control.task.join(timeout=2)
    assert engine.control.task.value["error"] == "ControlConflict"
    assert writes(engine) == []


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
@pytest.mark.parametrize(
    "labels", [{}, {"io.gtnh-admin.gtnh-control.owner": "old-owner"}]
)
def test_configured_name_controls_existing_container_without_owner(
    engine, action, labels
):
    existing(engine)
    engine.labels = labels
    if action == "start":
        result = engine.client.post(BASE + "/start")
        assert result.status_code == 200 and result.json["message"] == "服务已经启动"
        assert writes(engine) == []
    else:
        assert finish(engine, action)["status"] == "succeeded"
        assert ("POST", "/containers/" + "a" * 64 + "/stop") in writes(engine)


def test_new_controller_stops_container_from_previous_start_by_name(engine):
    assert finish(engine, "start")["status"] == "succeeded"
    previous_id = engine.id
    other = create_app()
    engine.client, engine.control = (
        other.test_client(),
        other.extensions["core"].control,
    )
    engine.calls.clear()
    assert finish(engine, "stop")["status"] == "succeeded"
    assert writes(engine) == [
        ("POST", f"/containers/{previous_id}/stop"),
    ]


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("status", "paused", "ControlConflict"),
        ("signal", "SIGKILL", "ControlConflict"),
        ("auto_remove", True, "ControlConflict"),
        ("fail", "/containers/" + "a" * 64 + "/stop", "ControlUncertain"),
    ],
)
def test_failed_stop_never_removes_or_starts(engine, field, value, error):
    existing(engine)
    setattr(engine, field, value)
    if field == "status":
        response = engine.client.post(BASE + "/restart")
        assert response.status_code == 200 and response.json["code"] == 1103
        assert writes(engine) == []
        return
    operation = finish(engine, "restart")
    assert operation["error"] == error
    assert operation["status"] in ("failed", "uncertain")
    assert all(
        method != "DELETE" and not path.endswith("/start")
        for method, path in writes(engine)
    )
    assert "private" not in json.dumps(operation)


@pytest.mark.parametrize("action", ["start", "restart", "validate"])
def test_missing_image_does_not_create_or_pull(engine, action):
    engine.image_missing = True
    assert engine.client.post(BASE + "/" + action).json["code"] == 1102
    assert engine.control.task is None
    assert writes(engine) == []


def test_failed_start_reuses_created_container_on_next_request(engine):
    engine.fail = "/containers/" + "1" * 64 + "/start"
    assert finish(engine, "start")["status"] == "uncertain"
    assert engine.exists and engine.status == "created"
    assert not any(method == "DELETE" for method, _ in writes(engine))
    engine.fail = None
    assert finish(engine, "restart")["status"] == "succeeded"
    assert engine.created == 1
    assert engine.exists


def test_stop_timeout_does_not_block_later_explicit_requests(engine, caplog):
    existing(engine)
    engine.delay = "/containers/" + engine.id + "/stop"
    engine.control.control_timeout = 0.02
    assert finish(engine, "stop")["status"] == "uncertain"
    assert len(writes(engine)) == 1
    assert "ControlUncertain" in caplog.text
    assert not (engine.control.workspace / "operation.json").exists()
    engine.delay = None
    other = create_app()
    engine.client, engine.control = (
        other.test_client(),
        other.extensions["core"].control,
    )
    result = engine.client.post(BASE + "/start")
    assert result.status_code == 200 and result.json["message"] == "服务已经启动"
    assert len(writes(engine)) == 1
    assert finish(engine, "stop")["status"] == "succeeded"
    assert engine.exists and engine.status == "exited"


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
@pytest.mark.parametrize("other_worker", [False, True])
def test_repeated_operations_are_submitted_independently(engine, action, other_worker):
    existing(engine, "exited" if action == "start" else "running")
    engine.delay = f"/containers/{engine.id}/" + (
        "start" if action == "start" else "stop"
    )
    first = engine.client.post(BASE + "/" + action)
    first_task = engine.control.task
    assert engine.entered.wait(timeout=1)
    other = create_app() if other_worker else engine.app
    other_client = other.test_client()
    try:
        repeat = other_client.post(BASE + "/" + action)
        second_task = other.extensions["core"].control.task
        for response in (first, repeat):
            assert response.status_code == 202
            data = response.json["data"]
            assert data["accepted"] and data["in_progress"]
            assert data["state"] == ("stopped" if action == "start" else "started")
            assert (
                response.json["message"]
                == {
                    "start": "正在启动服务",
                    "stop": "正在停止服务",
                    "restart": "正在重启服务",
                }[action]
            )
            assert "message" not in data
        assert first_task is not second_task
        gevent.sleep(0)
        assert sum(path == engine.delay for _, path, _ in engine.calls) == 2
        with gevent.Timeout(0.5):
            assert other_client.get(BASE + "/status").status_code == 200
            assert other_client.get("/api/v1/health").status_code == 200
        assert not (engine.control.workspace / "operation.lock").exists()
    finally:
        engine.gate.set()
        first_task.join(timeout=2)
        other.extensions["core"].control.task.join(timeout=2)
    assert first_task.ready() and second_task.ready()


def test_info_is_minimal_and_engine_failure_reports_unhealthy(engine):
    result = engine.client.get(BASE + "/info")
    assert result.status_code == 200
    assert result.json["message"] == "ok"
    data = result.json["data"]
    assert set(data) == {"healthy", "elapsed_ms"}
    assert data["healthy"] is True and data["elapsed_ms"] >= 0
    assert "secret" not in result.text and "private" not in result.text
    assert "docker" not in result.text.lower()
    engine.fail = "/version"
    failed = engine.client.get(BASE + "/info")
    assert failed.status_code == 200
    assert failed.json["message"] == "服务控制器不可用"
    assert set(failed.json["data"]) == {"healthy", "elapsed_ms"}
    assert failed.json["data"]["healthy"] is False
    assert engine.client.get(BASE + "/status").json["code"] == 1101


@pytest.mark.parametrize("status", ["created", "exited"])
def test_cleanup_removes_once_then_start_creates_new_instance(engine, status):
    existing(engine, status)
    original = engine.id
    result = engine.client.post(BASE + "/cleanup", headers={"X-Trace-ID": "cleanup-1"})
    assert result.status_code == 200
    assert result.headers["X-Trace-ID"] == "cleanup-1"
    assert result.headers["Cache-Control"] == "no-store"
    assert result.json["data"] == {"removed": True}
    assert result.json["message"] == "服务资源已清理"
    assert not engine.exists
    again = engine.client.post(BASE + "/cleanup")
    assert again.status_code == 200 and again.json["data"] == {"removed": False}
    assert again.json["message"] == "无需清理服务资源"
    assert writes(engine) == [("DELETE", f"/containers/{original}")]
    assert finish(engine, "start")["status"] == "succeeded"
    assert engine.id != original


@pytest.mark.parametrize(
    "status", ["running", "restarting", "paused", "dead", "removing"]
)
def test_cleanup_requires_stopped_service(engine, status):
    existing(engine, status)
    result = engine.client.post(BASE + "/cleanup")
    assert result.status_code == 200 and result.json["code"] == 1103
    assert result.json["message"] == "服务尚未停止，无法清理资源"
    assert writes(engine) == []


@pytest.mark.parametrize("code,expected", [(404, 0), (409, 1103), (500, 1101)])
def test_cleanup_does_not_retry_or_change_target(engine, code, expected):
    existing(engine, "exited")
    request = ("DELETE", f"/containers/{engine.id}")
    engine.replies[request] = code, "private engine details"
    result = engine.client.post(BASE + "/cleanup")
    assert result.status_code == 200 and result.json["code"] == expected
    assert b"private" not in result.data
    if code == 404:
        assert result.json["data"] == {"removed": False}
    assert writes(engine) == [request]


def test_cleanup_blocked_by_maintenance_or_unconfirmed_start(engine, monkeypatch):
    existing(engine, "exited")
    with engine.control.maintenance_window():
        assert engine.client.post(BASE + "/cleanup").json["code"] == 1103
    with monkeypatch.context() as patch:
        patch.setattr(service, "unsafe_restore", lambda workspace: True)
        assert engine.client.post(BASE + "/cleanup").json["code"] == 1103
    (engine.control.workspace / "start-test.pending").touch()
    assert engine.client.post(BASE + "/cleanup").json["code"] == 1103
    assert engine.calls == []


def test_cleanup_rejects_wrong_name(engine):
    existing(engine, "exited")
    engine.name = "other"
    assert engine.client.post(BASE + "/cleanup").json["code"] == 1103
    assert writes(engine) == []


@pytest.mark.parametrize("action", ["start", "stop", "restart", "validate", "cleanup"])
@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT"])
def test_wrong_write_methods_have_no_side_effects(engine, action, method):
    response = engine.client.open(BASE + "/" + action, method=method)
    assert response.status_code == 405 and engine.calls == []
    assert response.headers["Cache-Control"] == "no-store"


def test_parameters_are_rejected_and_docs_match_new_routes(engine):
    assert engine.client.post(BASE + "/validate?container=other").status_code == 400
    assert engine.client.post(BASE + "/cleanup?container=other").status_code == 400
    assert (
        engine.client.post(BASE + "/cleanup", json={"force": True}).status_code == 400
    )
    assert engine.client.post(BASE + "/start?container=other").status_code == 400
    assert engine.client.post(BASE + "/stop", json={"force": True}).status_code == 400
    assert engine.calls == []
    spec = engine.client.get("/api/v1/openapi.json").json
    assert spec["paths"][BASE + "/status"]["get"]["summary"] == "查询服务状态"
    for action in ("start", "stop", "restart", "validate", "cleanup", "status", "info"):
        method = "get" if action in ("status", "info") else "post"
        assert method in spec["paths"][BASE + "/" + action]
        old = "/api/v1/control/" + action
        assert old not in spec["paths"]
        assert engine.client.open(old, method=method.upper()).status_code == 404
        assert engine.client.get("/api/v1/" + action).status_code == 404
    for action in ("start", "stop"):
        assert {"200", "202"} <= spec["paths"][BASE + "/" + action]["post"][
            "responses"
        ].keys()
    status_schema = spec["components"]["schemas"]["ControlResponse"]["properties"][
        "data"
    ]
    name = next(
        item["$ref"] for item in status_schema["anyOf"] if "$ref" in item
    ).rsplit("/", 1)[-1]
    assert "operation" not in spec["components"]["schemas"][name]["properties"]


def test_runtime_initializes_even_with_modules_disabled(monkeypatch):
    for name in ("GTNH_ENABLED", "HEALTH_CHECK_ENABLED"):
        monkeypatch.setenv(name, "false")
    app = create_app()
    assert runtime.RUNTIME_PATH.is_dir()
    assert not (runtime.RUNTIME_PATH / "gtnh").exists()
    assert app.test_client().get("/api/v1/openapi.json").json["paths"] == {}


@pytest.mark.parametrize("source", ["yaml", "env"])
def test_old_control_settings_require_migration(config_file, monkeypatch, source):
    if source == "yaml":
        document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        gtnh = document["gtnh"]
        gtnh["control"] = gtnh.pop("server")
        config_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    else:
        monkeypatch.setenv("GTNH_CONTROL_TIMEOUT", "10")
    with pytest.raises(ConfigError, match="GTNH_SERVER_"):
        load_config()
    monkeypatch.setenv("GTNH_ENABLED", "false")
    assert load_config()["gtnh"] == {"enabled": False}


def test_disabling_gtnh_skips_driver_validation_and_initialization(monkeypatch):
    monkeypatch.setenv("GTNH_SERVER_TIMEOUT", "invalid")
    monkeypatch.setenv("GTNH_RCON_PORT", "invalid")
    monkeypatch.setenv("GTNH_ENABLED", "false")
    app = create_app()
    assert "core" not in app.extensions
    assert not (runtime.RUNTIME_PATH / "gtnh").exists()
    client = app.test_client()
    assert client.get("/api/v1/rcon/list").status_code == 404
    paths = client.get("/api/v1/openapi.json").json["paths"]
    for action in ("status", "info", "start", "stop", "restart", "validate", "cleanup"):
        method = "GET" if action in ("status", "info") else "POST"
        assert client.open(BASE + "/" + action, method=method).status_code == 404
        assert BASE + "/" + action not in paths
    monkeypatch.setenv("GTNH_ENABLED", "true")
    with pytest.raises(ConfigError):
        create_app()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ENGINE_URL", "http://localhost:2375"),
        ("ENGINE_URL", "unix://host/socket"),
        ("ENGINE_URL", "https://user:secret@host:2376"),
        ("ENGINE_TIMEOUT", "0"),
        ("CONTAINER_IMAGE", ""),
        ("CONTAINER_CONTAINER_NAME", "not a name"),
        ("CONTAINER_PORTS", '["65536:25565"]'),
        ("CONTAINER_PORTS", '["25565"]'),
        ("CONTAINER_PORTS", '["999.0.0.1:25565:25565"]'),
        ("CONTAINER_VOLUMES", '["../world:/server"]'),
        ("CONTAINER_VOLUMES", '["/srv:/server:garbage"]'),
        ("CONTAINER_VOLUMES", '["data:/server", "other:/server"]'),
        ("CONTAINER_ENVIRONMENT", '{"KEY": true}'),
    ],
)
def test_invalid_driver_environment_is_rejected(monkeypatch, name, value):
    monkeypatch.setenv(PREFIX + name, value)
    with pytest.raises(ConfigError):
        load_config()


def test_host_network_rejects_ports_and_environment_supplies_missing_sections(
    monkeypatch, config_file
):
    config_file.write_text(
        "app: {name: test, host: localhost, port: 8000}\n", encoding="utf-8"
    )
    monkeypatch.setenv(PREFIX + "CONTAINER_IMAGE", "test:local")
    monkeypatch.setenv(PREFIX + "CONTAINER_CONTAINER_NAME", "test")
    monkeypatch.setenv(PREFIX + "CONTAINER_NETWORK_MODE", "host")
    monkeypatch.setenv(PREFIX + "CONTAINER_PORTS", '["25565:25565"]')
    monkeypatch.setenv("GTNH_RCON_PASSWORD", "test-rcon-password")
    with pytest.raises(ConfigError):
        load_config()
    monkeypatch.setenv(PREFIX + "CONTAINER_PORTS", "[]")
    loaded = load_config()
    assert (
        loaded["gtnh"]["server"]["driver"]["config"]["container"]["image"]
        == "test:local"
    )


@pytest.mark.parametrize(
    "contents", ["{", "[]", '{"status":"uncertain","unconfirmed_stop":true}']
)
def test_legacy_journal_and_owner_files_are_ignored(engine, contents):
    for name in ("operation.json", "operation.lock", "owner", "owner.lock"):
        (engine.control.workspace / name).write_text(contents, encoding="utf-8")
    existing(engine)
    other = create_app()
    engine.client, engine.control = (
        other.test_client(),
        other.extensions["core"].control,
    )
    result = engine.client.post(BASE + "/start")
    assert result.status_code == 200 and result.json["message"] == "服务已经启动"
    assert finish(engine, "stop")["status"] == "succeeded"
    assert finish(engine, "start")["status"] == "succeeded"
    for name in ("operation.json", "operation.lock", "owner", "owner.lock"):
        assert (engine.control.workspace / name).read_text(encoding="utf-8") == contents


def test_dispatch_failure_does_not_write_to_engine(engine, monkeypatch):
    def fail_to_spawn(*args):
        raise RuntimeError("simulated dispatch failure")

    existing(engine, "created")
    monkeypatch.setattr(service.gevent, "spawn", fail_to_spawn)
    with pytest.raises(RuntimeError):
        engine.control.start()
    assert engine.calls and writes(engine) == [] and engine.control.task is None
    assert not (engine.control.workspace / "operation.lock").exists()


def test_failed_restart_keeps_stopped_instance(engine):
    existing(engine)
    engine.fail = "/containers/" + engine.id + "/start"
    operation = finish(engine, "restart")
    assert operation["status"] == "uncertain"
    assert engine.exists and engine.status == "exited"
    assert engine.created == 0


def test_driver_replies_validate_against_documented_schemas(engine):
    from schemas import (
        ControlInfoResponseSchema,
        ControlOperationResponseSchema,
        ControlResponseSchema,
    )

    response = engine.client.post(BASE + "/start")
    assert ControlOperationResponseSchema().validate(response.json) == {}
    engine.control.task.join(timeout=2)
    response = engine.client.post(BASE + "/start")
    assert response.status_code == 200
    assert ControlOperationResponseSchema().validate(response.json) == {}
    response = engine.client.get(BASE + "/status")
    assert ControlResponseSchema().validate(response.json) == {}
    response = engine.client.get(BASE + "/info")
    assert ControlInfoResponseSchema().validate(response.json) == {}
    engine.fail = "/version"
    response = engine.client.get(BASE + "/info")
    assert ControlInfoResponseSchema().validate(response.json) == {}


def test_tls_uses_explicit_certificate_paths_without_exposing_them(
    engine, tmp_path, monkeypatch
):
    for name in ("ca.pem", "cert.pem", "key.pem"):
        (tmp_path / name).write_text("test-only", encoding="ascii")
    monkeypatch.setenv(PREFIX + "ENGINE_URL", "https://engine.test:2376")
    monkeypatch.setenv(PREFIX + "ENGINE_CERT_DIR", str(tmp_path))
    real_send = docker.APIClient.send
    observed = []

    def checked_send(self, request, **kwargs):
        observed.append((request.url, self.verify, self.cert))
        return real_send(self, request, **kwargs)

    monkeypatch.setattr(docker.APIClient, "send", checked_send)
    response = create_app().test_client().get(BASE + "/info")
    assert response.json["data"]["healthy"]
    assert all(url.startswith("https://engine.test:2376/") for url, _, _ in observed)
    assert observed[0][1] == str(tmp_path / "ca.pem")
    assert observed[0][2] == (str(tmp_path / "cert.pem"), str(tmp_path / "key.pem"))
    assert "cert.pem" not in response.text and "key.pem" not in response.text


@pytest.mark.parametrize(
    ("file_enabled", "environment", "expected"),
    [(None, None, True), (False, "true", True), (True, "false", False)],
)
def test_control_follows_only_gtnh_switch(
    config_file, monkeypatch, file_enabled, environment, expected
):
    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    if file_enabled is None:
        document["gtnh"].pop("enabled")
    else:
        document["gtnh"]["enabled"] = file_enabled
    config_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    if environment is not None:
        monkeypatch.setenv("GTNH_ENABLED", environment)
    # 旧环境变量不再影响控制器，模块开关是唯一依据。
    monkeypatch.setenv("GTNH_SERVER_ENABLED", "false")
    app = create_app()
    assert ("core" in app.extensions) is expected
    assert (runtime.RUNTIME_PATH / "gtnh").exists() is expected
    paths = app.test_client().get("/api/v1/openapi.json").json["paths"]
    for action in ("status", "info", "start", "stop", "restart", "validate", "cleanup"):
        assert (BASE + "/" + action in paths) is expected


def test_removed_control_switch_is_rejected_in_enabled_module(config_file):
    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    document["gtnh"]["server"]["enabled"] = False
    config_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(ConfigError, match="enabled"):
        load_config()


def test_common_container_options_from_yaml_reach_engine(engine, config_file):
    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    document["gtnh"]["server"]["driver"]["config"]["container"].update(
        working_dir="/server",
        user=1000,
        hostname="gtnh",
        mem_limit="8g",
        mem_reservation="4g",
        shm_size="128m",
        cpus=2.5,
        dns=["1.1.1.1", "2001:4860:4860::8888"],
        extra_hosts={"host.docker.internal": "host-gateway", "nas": "192.0.2.10"},
        restart="unless-stopped",
    )
    config_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    engine.app = create_app()
    engine.client = engine.app.test_client()
    engine.control = engine.app.extensions["core"].control
    assert finish(engine, "start")["status"] == "succeeded"
    body = engine.created_body
    assert body["WorkingDir"] == "/server"
    assert body["User"] == "1000"
    assert body["Hostname"] == "gtnh"
    host = body["HostConfig"]
    assert host["Memory"] == 8 * 1024**3
    assert host["MemoryReservation"] == 4 * 1024**3
    assert host["ShmSize"] == 128 * 1024**2
    assert host["NanoCpus"] == 2_500_000_000
    assert host["Dns"] == ["1.1.1.1", "2001:4860:4860::8888"]
    assert set(host["ExtraHosts"]) == {
        "host.docker.internal:host-gateway",
        "nas:192.0.2.10",
    }
    assert host["RestartPolicy"] == {"Name": "unless-stopped", "MaximumRetryCount": 0}
    assert finish(engine, "stop")["status"] == "succeeded"


@pytest.mark.parametrize(
    ("value", "policy", "retries"),
    [
        ("no", "no", 0),
        ("always", "always", 0),
        ("unless-stopped", "unless-stopped", 0),
        ("on-failure", "on-failure", 0),
        ("on-failure:3", "on-failure", 3),
    ],
)
def test_restart_policy_translates_to_engine(
    engine, monkeypatch, value, policy, retries
):
    monkeypatch.setenv(PREFIX + "CONTAINER_RESTART", value)
    engine.control.driver_config = load_config()["gtnh"]["server"]["driver"]["config"]
    assert finish(engine, "start")["status"] == "succeeded"
    assert engine.created_body["HostConfig"]["RestartPolicy"] == {
        "Name": policy,
        "MaximumRetryCount": retries,
    }


def test_stop_can_stop_a_container_in_restart_loop(engine):
    existing(engine, status="restarting")
    assert finish(engine, "stop")["status"] == "succeeded"
    assert writes(engine) == [
        ("POST", f"/containers/{engine.id}/stop"),
    ]


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("working_dir", "/opt/gtnh", "/opt/gtnh"),
        ("user", "1000:1000", "1000:1000"),
        ("hostname", "gtnh", "gtnh"),
        ("mem_limit", "8GB", 8 * 1024**3),
        ("mem_reservation", "512mb", 512 * 1024**2),
        ("shm_size", "1.5m", 1572864),
        ("cpus", "2.5", 2.5),
        ("dns", '["1.1.1.1"]', ["1.1.1.1"]),
        ("extra_hosts", '{"nas":"192.0.2.10"}', {"nas": "192.0.2.10"}),
        ("restart", "on-failure:5", "on-failure:5"),
    ],
)
def test_common_option_environment_overrides_yaml(
    config_file, monkeypatch, field, value, expected
):
    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    document["gtnh"]["server"]["driver"]["config"]["container"][field] = {
        "invalid": True
    }
    config_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv(PREFIX + "CONTAINER_" + field.upper(), value)
    container = load_config()["gtnh"]["server"]["driver"]["config"]["container"]
    assert container[field] == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("working_dir", "server"),
        ("working_dir", "/server\u0000"),
        ("user", True),
        ("user", -1),
        ("hostname", "bad hostname"),
        ("mem_limit", True),
        ("mem_limit", -1),
        ("mem_limit", 1.5),
        ("mem_limit", "8GiB"),
        ("mem_limit", "bad"),
        ("mem_limit", 2**64),
        ("mem_reservation", -1),
        ("shm_size", "0.1b"),
        ("cpus", True),
        ("cpus", -1),
        ("cpus", "nan"),
        ("cpus", "inf"),
        ("cpus", "0.0000000001"),
        ("cpus", "10000000000"),
        ("dns", "1.1.1.1"),
        ("dns", ["dns.example"]),
        ("extra_hosts", {"nas": "invalid"}),
        ("extra_hosts", {"bad host": "127.0.0.1"}),
        ("restart", False),
        ("restart", "always:3"),
        ("restart", "on-failure:-1"),
        ("restart", "on-failure:2147483648"),
        ("restart", "on-failure:3\n"),
        ("jvm", {"xms": "1025M", "xmx": "1G"}),
        ("jvm", {"xms": "0G"}),
        ("jvm", {"xmx": "12G -jar other"}),
        ("jvm", {"args": []}),
        ("proxychains", {"enabled": True}),
        ("proxychains", "false"),
        ("proxychains", 1),
        ("proxychains", None),
        ("proxychains", "proxychains -q"),
        ("proxychains", "bin/proxychains"),
        ("proxychains", "/opt/../bin/proxychains"),
        ("proxychains", "proxychains;java"),
        ("privileged", True),
        ("auto_remove", True),
        ("restart_policy", {"Name": "always"}),
    ],
)
def test_invalid_common_container_option_fails_at_config_load(
    config_file, field, value
):
    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    document["gtnh"]["server"]["driver"]["config"]["container"][field] = value
    config_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config()


@pytest.mark.parametrize(
    "field",
    [
        "entrypoint",
        "command",
        "labels",
        "pids_limit",
        "tty",
        "stdin_open",
        "read_only",
        "init",
    ],
)
def test_removed_container_options(config_file, monkeypatch, field):
    monkeypatch.setenv(PREFIX + "CONTAINER_" + field.upper(), "unused")
    assert field not in load_config()["gtnh"]["server"]["driver"]["config"]["container"]
    doc = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    doc["gtnh"]["server"]["driver"]["config"]["container"][field] = (
        {} if field == "labels" else None
    )
    config_file.write_text(yaml.safe_dump(doc), encoding="utf-8")
    with pytest.raises(ConfigError, match=field):
        load_config()


def test_memory_reservation_cannot_exceed_limit(config_file):
    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    document["gtnh"]["server"]["driver"]["config"]["container"].update(
        mem_limit="1g", mem_reservation="2g"
    )
    config_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(ConfigError, match="mem_reservation"):
        load_config()


@pytest.mark.parametrize("value", ["1", " false", "", "null"])
def test_invalid_proxychains_environment_is_rejected(monkeypatch, value):
    monkeypatch.setenv(PREFIX + "CONTAINER_PROXYCHAINS", value)
    with pytest.raises(ConfigError):
        load_config()


def test_new_fields_are_skipped_when_gtnh_is_disabled(monkeypatch):
    monkeypatch.setenv("GTNH_ENABLED", "false")
    monkeypatch.setenv(PREFIX + "CONTAINER_JVM_XMS", "invalid")
    monkeypatch.setenv(PREFIX + "CONTAINER_PROXYCHAINS", "1")
    monkeypatch.setenv(PREFIX + "CONTAINER_CPUS", "invalid")
    assert load_config()["gtnh"] == {"enabled": False}


def test_legacy_operation_lock_is_ignored_even_when_held(engine, tmp_path):
    lock_path = engine.control.workspace / "operation.lock"
    ready = tmp_path / "ready"
    code = """
import portalocker, sys, time
from pathlib import Path
with portalocker.Lock(sys.argv[1], mode="a", timeout=0):
    Path(sys.argv[2]).write_text("ready")
    time.sleep(30)
"""
    child = subprocess.Popen([sys.executable, "-c", code, str(lock_path), str(ready)])
    try:
        deadline = time.monotonic() + 5
        while (
            not ready.exists() and child.poll() is None and time.monotonic() < deadline
        ):
            time.sleep(0.02)
        assert ready.exists()
        assert finish(engine, "start")["status"] == "succeeded"
        assert finish(engine, "stop")["status"] == "succeeded"
    finally:
        child.terminate()
        child.wait(timeout=5)
    assert lock_path.exists()
    assert finish(engine, "start")["status"] == "succeeded"


@pytest.mark.parametrize("value", [None, ""])
def test_missing_container_name_is_persisted_and_reused(engine, value):
    settings = deepcopy(engine.control.settings)
    settings["driver"]["config"]["container"]["container_name"] = value
    workspace = engine.control.workspace / "auto-name"
    first = service.DockerGTNHControl(
        settings,
        workspace,
        engine_timeout=settings["driver"]["config"]["engine"]["timeout"],
        control_timeout=settings["timeout"],
    )
    assert re.fullmatch(r"gtnh-admin-[0-9a-f]{32}", first.container_name)
    assert (workspace / "container_name").read_text(
        encoding="ascii"
    ) == first.container_name
    with portalocker.Lock(workspace / "container_name.lock", mode="a", timeout=0):
        second = service.DockerGTNHControl(
            settings,
            workspace,
            engine_timeout=settings["driver"]["config"]["engine"]["timeout"],
            control_timeout=settings["timeout"],
        )
    assert first.container_name == second.container_name
    assert engine.calls == []
    assert not (workspace / "owner").exists()
    assert not (workspace / "owner.lock").exists()
    assert not (workspace / "operation.lock").exists()
    assert (workspace / "container_name.lock").exists()


def test_configured_name_overrides_persisted_name_without_changing_it(engine):
    settings = deepcopy(engine.control.settings)
    options = settings["driver"]["config"]["container"]
    options.pop("container_name")
    workspace = engine.control.workspace / "auto-name"
    generated = service.DockerGTNHControl(
        settings,
        workspace,
        engine_timeout=settings["driver"]["config"]["engine"]["timeout"],
        control_timeout=settings["timeout"],
    ).container_name
    options["container_name"] = "configured-gtnh"
    configured = service.DockerGTNHControl(
        settings,
        workspace,
        engine_timeout=settings["driver"]["config"]["engine"]["timeout"],
        control_timeout=settings["timeout"],
    )
    assert configured.container_name == "configured-gtnh"
    assert (workspace / "container_name").read_text(encoding="ascii") == generated
    options["container_name"] = None
    assert (
        service.DockerGTNHControl(
            settings,
            workspace,
            engine_timeout=settings["driver"]["config"]["engine"]["timeout"],
            control_timeout=settings["timeout"],
        ).container_name
        == generated
    )


def test_generated_name_is_used_for_inspection_and_creation(engine):
    settings = deepcopy(engine.control.settings)
    settings["driver"]["config"]["container"].pop("container_name")
    control = service.DockerGTNHControl(
        settings,
        engine.control.workspace,
        engine_timeout=settings["driver"]["config"]["engine"]["timeout"],
        control_timeout=settings["timeout"],
    )
    engine.name = engine.lookup_name = control.container_name
    engine.control = control
    engine.app.extensions["core"].control = control
    assert finish(engine, "start")["status"] == "succeeded"
    assert engine.created == 1
    assert engine.client.get(BASE + "/status").json["data"]["state"] == "started"
    assert not engine.created_body.get("Labels")
    assert finish(engine, "stop")["status"] == "succeeded"


def test_generated_name_is_shared_across_processes(engine):
    settings = deepcopy(engine.control.settings)
    settings["driver"]["config"]["container"].pop("container_name")
    workspace = engine.control.workspace / "concurrent-name"
    code = """
import json, sys
from pathlib import Path
from service.control_service import DockerGTNHControl
settings = json.loads(sys.argv[1])
control = DockerGTNHControl(
    settings,
    Path(sys.argv[2]),
    engine_timeout=settings["driver"]["config"]["engine"]["timeout"],
    control_timeout=settings["timeout"],
)
print(control.container_name)
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, json.dumps(settings), str(workspace)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=os.environ
            | {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        )
        for _ in range(2)
    ]
    try:
        results = [process.communicate(timeout=10) for process in processes]
        assert all(process.returncode == 0 for process in processes), results
        assert results[0][0].strip() == results[1][0].strip()
        assert (workspace / "container_name").read_text(encoding="ascii") == results[0][
            0
        ].strip()
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


@pytest.mark.parametrize("name", ["", "../other", "bad name"])
def test_invalid_saved_name_is_rejected_but_explicit_config_takes_priority(
    engine, name
):
    settings = deepcopy(engine.control.settings)
    workspace = engine.control.workspace
    (workspace / "container_name").write_text(name, encoding="ascii")
    assert (
        service.DockerGTNHControl(
            settings,
            workspace,
            engine_timeout=settings["driver"]["config"]["engine"]["timeout"],
            control_timeout=settings["timeout"],
        ).container_name
        == "gtnh-admin"
    )
    settings["driver"]["config"]["container"]["container_name"] = None
    with pytest.raises(ValueError, match="持久化容器名称无效"):
        service.DockerGTNHControl(
            settings,
            workspace,
            engine_timeout=settings["driver"]["config"]["engine"]["timeout"],
            control_timeout=settings["timeout"],
        )


@pytest.mark.parametrize("name", [None, "", "custom-gtnh"])
def test_optional_container_name_and_environment_priority(
    config_file, monkeypatch, name
):
    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    container = document["gtnh"]["server"]["driver"]["config"]["container"]
    container["container_name"] = name
    config_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    assert (
        load_config()["gtnh"]["server"]["driver"]["config"]["container"][
            "container_name"
        ]
        == name
    )
    monkeypatch.setenv(PREFIX + "CONTAINER_CONTAINER_NAME", "environment-gtnh")
    assert (
        load_config()["gtnh"]["server"]["driver"]["config"]["container"][
            "container_name"
        ]
        == "environment-gtnh"
    )
    monkeypatch.setenv(PREFIX + "CONTAINER_CONTAINER_NAME", "")
    assert (
        load_config()["gtnh"]["server"]["driver"]["config"]["container"][
            "container_name"
        ]
        == ""
    )


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_removing_is_reported_without_a_new_task(engine, action):
    from schemas import ControlOperationResponseSchema, ControlResponseSchema

    existing(engine, "removing")
    response = engine.client.get(BASE + "/status")
    assert response.json["message"] == "服务正在停止"
    assert set(response.json["data"]) == {"state", "running", "ready", "checked_at"}
    assert response.json["data"]["state"] == "stopping"
    assert response.json["data"]["running"] is False
    assert response.json["data"]["ready"] is False
    assert ControlResponseSchema().validate(response.json) == {}
    result = engine.client.post(BASE + "/" + action)
    assert result.status_code == 202 and result.json["code"] == 0
    assert result.json["data"] == {
        "accepted": False,
        "in_progress": True,
        "state": "stopping",
    }
    assert result.json["message"] == "服务正在停止"
    assert ControlOperationResponseSchema().validate(result.json) == {}
    assert engine.control.task is None and writes(engine) == []
    # 每次查询读取 Engine，不把移除状态缓存到 worker 或任务文件。
    engine.exists = False
    result = engine.client.get(BASE + "/status")
    assert result.json["data"]["state"] == "stopped"
    assert result.json["message"] == "服务已经停止"
    assert "container_id" not in result.json["data"]


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_background_detects_removing_after_submission(engine, action, caplog):
    existing(engine, "exited" if action == "start" else "running")
    result = engine.client.post(BASE + "/" + action)
    assert result.status_code == 202 and result.json["data"]["accepted"]
    existing(engine, "removing")
    engine.control.task.join(timeout=2)
    assert engine.control.task.value["status"] == "in_progress"
    assert "服务正在停止，忽略" in caplog.text and "ControlUncertain" not in caplog.text
    assert writes(engine) == []


@pytest.mark.parametrize("action", ["stop", "restart"])
@pytest.mark.parametrize("status", [404, 409])
def test_stop_error_never_starts_a_replacement(engine, action, status):
    existing(engine)
    target = f"/containers/{engine.id}/stop"
    engine.replies["POST", target] = (status, "unavailable")
    result = finish(engine, action)
    if action == "stop" and status == 404:
        assert result == {"status": "succeeded"}
    else:
        assert result["error"] == "ControlConflict"
    assert writes(engine) == [("POST", target)]


def test_start_missing_container_is_not_reported_as_success(engine, caplog):
    engine.replies["POST", "/containers/" + "1" * 64 + "/start"] = (
        404,
        "No such container",
    )
    assert finish(engine, "start") == {"status": "failed", "error": "ControlConflict"}
    assert "服务不存在，启动失败" in caplog.text


def test_create_conflict_rechecks_name_once(engine):
    engine.replies["POST", "/containers/create"] = (409, "name in use")
    engine.delay = "/containers/create"
    request = gevent.spawn(engine.client.post, BASE + "/validate")
    try:
        assert engine.entered.wait(timeout=1)
        existing(engine, "created")
    finally:
        engine.gate.set()
    assert request.get(timeout=2).status_code == 200
    assert writes(engine) == [("POST", "/containers/create")]
    assert engine.calls[-1][1] == "/containers/gtnh-admin/json"


def test_create_conflict_without_matching_container_fails(engine):
    engine.replies["POST", "/containers/create"] = (409, "conflict")
    assert engine.client.post(BASE + "/start").json["code"] == 1103
    assert writes(engine) == [("POST", "/containers/create")]
    assert engine.control.task is None


def test_start_stop_restart_share_id_without_image_lookup(engine):
    assert engine.client.post(BASE + "/validate").status_code == 200
    original = engine.id
    engine.fail = "/images/gtnh:local/json"
    for action in ("start", "stop", "restart", "restart"):
        assert finish(engine, action)["status"] == "succeeded"
        assert engine.id == original and engine.created == 1
    assert engine.status == "running"


def test_maintenance_cycle_reuses_same_container(engine):
    existing(engine)
    original = engine.id
    with engine.control.maintenance_window():
        engine.control.stop_for_maintenance()
        assert engine.control.maintenance_service_state() == "stopped"
        engine.control.start_for_maintenance()
        assert engine.control.maintenance_service_state() == "started"
    assert writes(engine) == [
        ("POST", f"/containers/{original}/stop"),
        ("POST", f"/containers/{original}/start"),
    ]


@pytest.mark.parametrize("action", ["validate", "start", "restart"])
def test_create_failure_does_not_dispatch_or_retry(engine, action):
    engine.replies["POST", "/containers/create"] = (500, "private failure")
    response = engine.client.post(BASE + "/" + action)
    assert (
        response.status_code == 200
        and response.json["code"] == 1101
        and "private" not in response.text
    )
    assert writes(engine) == [("POST", "/containers/create")]
    assert engine.control.task is None


def test_preflight_rejects_id_lookup_with_different_name(engine):
    existing(engine)
    engine.name = "unrelated"
    assert engine.client.get(BASE + "/status").json["code"] == 1103
    assert writes(engine) == []


def test_image_lookup_failure_does_not_accept_task(engine):
    engine.fail = "/images/gtnh:local/json"
    assert engine.client.post(BASE + "/start").json["code"] == 1101
    assert writes(engine) == [] and engine.control.task is None


def test_app_passes_configured_timeouts_to_controller(engine, monkeypatch):
    monkeypatch.setenv(PREFIX + "ENGINE_TIMEOUT", "3")
    monkeypatch.setenv("GTNH_SERVER_TIMEOUT", "17")
    control = create_app().extensions["core"].control
    assert control.engine_timeout == 3
    assert control.control_timeout == 17
    assert engine.calls == []


def test_stop_can_outlast_engine_timeout(engine):
    existing(engine)
    control = service.DockerGTNHControl(
        engine.control.settings,
        engine.control.workspace,
        engine_timeout=0.02,
        control_timeout=1,
    )
    engine.control = control
    engine.app.extensions["core"].control = control
    engine.delay = f"/containers/{engine.id}/stop"
    result = engine.client.post(BASE + "/stop")
    assert result.status_code == 202
    try:
        assert engine.entered.wait(timeout=1)
        gevent.sleep(0.05)
        assert not control.task.ready()
    finally:
        engine.gate.set()
        control.task.join(timeout=2)
    assert control.task.value == {"status": "succeeded"}
    assert engine.exists and engine.status == "exited"


@pytest.mark.parametrize(
    ("status", "expected_message"),
    [
        ("running", "服务已经启动"),
        ("created", "服务已经停止"),
        ("exited", "服务已经停止"),
        ("paused", "服务状态异常"),
        ("restarting", "服务正在重启"),
        ("dead", "服务状态异常"),
        ("custom-unknown", "服务状态异常"),
    ],
)
def test_status_messages_describe_service_without_container_jargon(
    engine, status, expected_message
):
    existing(engine, status=status)
    response = engine.client.get(BASE + "/status")
    assert response.status_code == 200
    assert response.json["message"] == expected_message
    assert set(response.json["data"]) == {"state", "running", "ready", "checked_at"}
    assert response.json["data"]["ready"] is (status == "running")
    assert "容器" not in response.json["message"]
    assert "RCON" not in response.json["message"]


def test_status_ignores_previous_startup_marker(engine, monkeypatch):
    existing(engine)

    engine.started_at = "2026-12-18T07:40:00Z"
    response = engine.client.get(BASE + "/status")
    assert response.status_code == 200
    assert response.json["data"]["state"] == "starting"
    assert response.json["data"]["running"] is True
    assert response.json["data"]["ready"] is False
    assert response.json["message"] == "服务正在启动"


@pytest.mark.parametrize(
    ("source_id", "state", "message"),
    [
        (None, "restoring", "服务正在恢复"),
        (str(uuid4()), "restoring", "服务正在恢复"),
    ],
)
def test_status_reports_active_archive_operation(engine, source_id, state, message):
    existing(engine)
    model.init_database(engine.control.workspace)
    with model.database(engine.control.workspace) as db:
        db.execute(
            """INSERT INTO snapshot_restore
               (id, server_dir, snapshot_id, source_id, state)
               VALUES (?, ?, ?, ?, 'switching')""",
            (str(uuid4()), str(engine.control.workspace), str(uuid4()), source_id),
        )
    response = engine.client.get(BASE + "/status")
    assert response.status_code == 200
    assert response.json["data"]["state"] == state
    assert response.json["data"]["running"] is True
    assert response.json["data"]["ready"] is False
    assert response.json["message"] == message


def test_active_archive_status_does_not_require_engine_access(engine, monkeypatch):
    model.init_database(engine.control.workspace)
    with model.database(engine.control.workspace) as db:
        db.execute(
            """INSERT INTO snapshot_restore
               (id, server_dir, snapshot_id, state)
               VALUES (?, ?, ?, 'switching')""",
            (str(uuid4()), str(engine.control.workspace), str(uuid4())),
        )

    def unavailable():
        raise service.EngineUnavailable()

    monkeypatch.setattr(engine.control, "_state", unavailable)
    response = engine.client.get(BASE + "/status")
    assert response.status_code == 200
    assert response.json["data"]["state"] == "restoring"
    assert response.json["data"]["running"] is False


@pytest.mark.parametrize(
    ("status", "expected_message"),
    [("dead", "服务状态异常"), ("custom-unknown", "服务状态异常")],
)
def test_unsupported_states_report_snapshot_and_reject_operations(
    engine, status, expected_message
):
    existing(engine, status=status)
    status_response = engine.client.get(BASE + "/status").json
    assert status_response["message"] == expected_message
    assert status_response["data"]["state"] == "unavailable"
    assert status_response["data"]["running"] is False
    assert status_response["data"]["ready"] is False

    start_response = engine.client.post(BASE + "/start")
    assert start_response.status_code == 200 and start_response.json["code"] == 1103
    assert start_response.json["message"] == f"{expected_message}，无法启动"
    assert engine.control.task is None

    for action in ("stop", "restart"):
        response = engine.client.post(BASE + "/" + action)
        assert response.status_code == 200 and response.json["code"] == 1103
    assert engine.control.task is None
    assert writes(engine) == []


def test_background_start_handles_concurrent_running_and_exited_states(engine):
    existing(engine, "created")
    response = engine.client.post(BASE + "/start")
    assert response.status_code == 202
    existing(engine, status="running")
    engine.control.task.join(timeout=2)
    assert engine.control.task.value == {"status": "succeeded"}
    assert writes(engine) == []

    existing(engine, "created")
    old_id = engine.id
    response = engine.client.post(BASE + "/start")
    assert response.status_code == 202
    existing(engine, status="exited")
    engine.control.task.join(timeout=2)
    assert engine.control.task.value == {"status": "succeeded"}
    assert writes(engine) == [
        ("POST", f"/containers/{old_id}/start"),
    ]


@pytest.mark.parametrize("action", ["start", "restart"])
def test_queued_start_holds_shared_maintenance_lock(engine, action):
    from service.maintenance import maintenance_lock

    assert engine.client.post(BASE + "/" + action).status_code == 202
    assert engine.client.post(BASE + "/cleanup").json["code"] == 1103
    with pytest.raises(portalocker.exceptions.AlreadyLocked):
        with maintenance_lock(engine.control.workspace):
            pytest.fail("已提交的启动任务应阻止恢复")
    with maintenance_lock(engine.control.workspace, shared=True):
        engine.control.task.get(timeout=2)
    with maintenance_lock(engine.control.workspace):
        assert engine.client.post(BASE + "/start").status_code == 200
        assert engine.client.post(BASE + "/restart").json["code"] == 1103
    assert not list(engine.control.workspace.glob("start-*.pending"))


def test_queued_stop_holds_shared_maintenance_lock(engine):
    from service.maintenance import maintenance_lock

    existing(engine)
    with maintenance_lock(engine.control.workspace):
        blocked = engine.client.post(BASE + "/stop")
        assert blocked.status_code == 200 and blocked.json["code"] == 1103
        assert blocked.json["message"] == "存档维护中或状态无法确认，暂时无法执行此操作"
    engine.delay = f"/containers/{engine.id}/stop"
    assert engine.client.post(BASE + "/stop").status_code == 202
    with pytest.raises(portalocker.exceptions.AlreadyLocked):
        with maintenance_lock(engine.control.workspace):
            pytest.fail("已提交的停止任务应阻止恢复")
    engine.gate.set()
    with maintenance_lock(engine.control.workspace, shared=True):
        engine.control.task.get(timeout=2)


def test_direct_maintenance_lifecycle_helpers(engine, monkeypatch):
    running = service.ContainerState(SimpleNamespace(status="running"))
    states = iter([running, service.ContainerState()])
    monkeypatch.setattr(engine.control, "_state", lambda: next(states))
    monkeypatch.setattr(engine.control, "_run_stop", lambda: {"status": "succeeded"})
    engine.control.stop_for_maintenance()

    monkeypatch.setattr(engine.control, "_run_start", lambda: {"status": "succeeded"})
    monkeypatch.setattr(engine.control, "_state", lambda: running)
    monkeypatch.setattr(engine.control, "_running_phase", lambda state: "started")
    engine.control.start_for_maintenance()


def test_unconfirmed_start_leaves_restore_guard(engine):
    engine.fail = "/containers/" + "1" * 64 + "/start"
    assert finish(engine, "start")["status"] == "uncertain"
    assert len(list(engine.control.workspace.glob("start-*.pending"))) == 1


def test_lifecycle_markers_are_scoped_to_current_run(engine, monkeypatch):
    existing(engine)
    engine.started_at = "2026-12-18T08:00:00.000000001Z"
    listener = engine.app.extensions["core"].listener
    lines = []
    monkeypatch.setattr(engine.control, "iter_stdout", lambda since: iter(lines))
    other = create_app().extensions["core"].control
    done = 'Done (5.167s)! For help, type "help" or "?"'

    def emit(index, text, thread="Server thread"):
        lines.append(
            (
                f"2026-12-18T08:00:0{index}.000000002Z",
                f"[08:00:00] [{thread}/INFO]: " + text,
            )
        )
        listener.sync()
        return other.status()["state"]

    assert emit(1, "Starting minecraft server version 1.7.10") == "starting"
    assert emit(2, "<Steve> " + done) == "starting"
    assert emit(3, done, "Other") == "starting"
    assert emit(4, "\x1b[32m" + done + "\x1b[0m") == "started"
    assert other.maintenance_service_state() == "started"
    assert emit(5, "Stopping server", "Server Shutdown Thread") == "stopping"
    assert not other.status()["ready"]
    for action in ("start", "stop", "restart"):
        result = engine.client.post(BASE + "/" + action).json["data"]
        assert not result["accepted"] and result["state"] == "stopping"
    assert writes(engine) == []
    assert other.maintenance_service_state() == "stopping"
    engine.status = "exited"
    assert other.status()["state"] == "stopped"
    engine.status = "running"
    engine.started_at = "2026-12-18T08:01:00Z"
    assert other.status()["state"] == "starting"


def test_logs_read_stopped_service_without_writes(engine, monkeypatch):
    url = BASE + "/logs"
    missing = engine.client.get(url).json
    assert missing["data"]["lines"] == []
    assert missing["message"] == "暂无服务日志"
    existing(engine, "exited")
    output = b"\x1b[31mfirst\x1b[0m\r\nsecond\nthird"
    tails = []

    def logs(container, **kwargs):
        assert kwargs["stdout"] and kwargs["stderr"]
        assert not kwargs["follow"] and not kwargs["stream"]
        tails.append(kwargs["tail"])
        return output

    monkeypatch.setattr(docker.models.containers.Container, "logs", logs)
    result = engine.client.get(url)
    assert result.cache_control.no_store
    assert result.json["data"]["lines"] == ["first", "second", "third"]
    assert engine.client.get(url + "?skip=1&lines=1").json["data"]["lines"] == [
        "second"
    ]
    empty = engine.client.get(url + "?skip=3").json
    assert empty["data"]["lines"] == []
    assert empty["message"] == "超出查询范围"
    assert tails == [10, 2, 13]
    output = ("长" * 5000 + "end").encode()
    (line,) = engine.client.get(url).json["data"]["lines"]
    assert line.startswith("…") and line.endswith("end") and len(line.encode()) <= 8192
    assert not writes(engine)


def test_logs_reject_invalid_windows_before_engine_access(engine):
    for query in ("lines=0", "lines=101", "skip=-1", "skip=9991", "page=1", "lines=x"):
        assert engine.client.get(BASE + "/logs?" + query).status_code == 422
    assert engine.client.get(BASE + "/logs?skip=1&skip=2").status_code == 400
    assert engine.client.get(BASE + "/logs", data="body").status_code == 400
    assert not engine.calls


def test_follow_releases_stream_and_outlives_query_timeout(engine, monkeypatch):
    existing(engine)
    engine.control.engine_timeout = 0.05
    closed = Event()

    def logs(container, **kwargs):
        assert kwargs["follow"] and kwargs["stream"]
        try:
            gevent.sleep(0.1)
            yield b"2026-12-18T08:00:00.111111111Z hello\n"
        finally:
            closed.set()

    monkeypatch.setattr(docker.models.containers.Container, "logs", logs)
    stream = engine.control.iter_stdout("", follow=True)
    assert next(stream)[1] == "hello"
    stream.close()
    assert closed.is_set()
