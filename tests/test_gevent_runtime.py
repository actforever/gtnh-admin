"""隔离进程验证 gevent/socket 并发模型，不代表 Linux Gunicorn 验收。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# 子进程在导入 Flask、HTTP 客户端和应用模块前完成 monkey patch。
_CHILD_SCRIPT = r"""
from gevent import monkey
monkey.patch_all()

import json
import sys
import struct
from contextlib import nullcontext
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace

import gevent
from gevent.event import AsyncResult, Event
from gevent.pywsgi import WSGIServer
from gevent.server import StreamServer

from utils import config

mode, config_path, server_kind = sys.argv[1:]
expected_command = "whitelist add Steve" if mode == "write_timeout" else "list"
request_path = (
    "/api/v1/rcon/whitelist/add?player_name=Steve"
    if mode == "write_timeout" else "/api/v1/rcon/list"
)
if mode == "snapshot":
    expected_command = "backup start " + "a" * 32
    request_path = "/api/v1/snapshot/create"
command_received = Event()
release_reply = Event()
connection_closed = AsyncResult()
connections = []
commands = []


def read_exact(connection, size):
    data = b""
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        if not chunk:
            raise AssertionError("RCON client closed before sending its request")
        data += chunk
    return data


def read_packet(connection):
    size = struct.unpack("<i", read_exact(connection, 4))[0]
    assert 10 <= size <= 4096
    body = read_exact(connection, size)
    assert body[-2:] == b"\x00\x00"
    request_id, packet_type = struct.unpack("<ii", body[:8])
    return request_id, packet_type, body[8:-2].decode("utf-8")


def packet(request_id, packet_type, text):
    body = struct.pack("<ii", request_id, packet_type) + text.encode() + b"\x00\x00"
    return struct.pack("<i", len(body)) + body


def trickle_reply(connection, reply):
    # 每次读都可获得数据，只有整次操作截止时间能及时终止查询。
    for value in reply:
        connection.sendall(bytes([value]))
        gevent.sleep(0.05)


def rcon_handler(connection, address):
    connections.append(connection)
    sender = None
    try:
        request_id, packet_type, text = read_packet(connection)
        assert packet_type == 3 and text == "test-rcon-password"
        connection.sendall(packet(request_id, 2, ""))
        request_id, packet_type, text = read_packet(connection)
        if mode == "write_timeout":
            assert packet_type == 2 and text == "whitelist list"
            empty = "There are no whitelisted players"
            connection.sendall(packet(request_id, 0, empty))
            request_id, packet_type, text = read_packet(connection)
        assert packet_type == 2 and text == expected_command
        commands.append(text)
        command_received.set()
        if mode in ("success", "snapshot"):
            assert release_reply.wait(timeout=5), "HTTP health request never completed"
            reply = ("Rcon launched a manual backup!" if mode == "snapshot"
                     else "There are 1/20 players online: Steve")
            connection.sendall(packet(request_id, 0, reply))
        else:
            reply_text = (
                "Added" + " " * 200 + "Steve to the whitelist"
                if mode == "write_timeout"
                else "There are 1/20 players online:" + " " * 200 + "Steve"
            )
            reply = packet(request_id, 0, reply_text)
            sender = gevent.spawn(trickle_reply, connection, reply)
        try:
            assert connection.recv(1) == b"", "Unexpected extra RCON command"
        except ConnectionResetError as ex:
            # Windows 客户端在响应仍持续写入时超时关闭，服务端可能收到 RST。
            if sender is None or getattr(ex, "winerror", None) != 10054:
                raise
        connection_closed.set(True)
    except Exception as ex:
        connection_closed.set_exception(ex)
    finally:
        if sender is not None:
            sender.kill(block=True)
        connection.close()


rcon_server = StreamServer(("127.0.0.1", 0), rcon_handler)
rcon_server.start()
Path(config_path).write_text(
    json.dumps({
        "app": {
            "name": "gevent-test", "host": "127.0.0.1", "port": 8000,
            "docs": {"port": 8001},
        },
        "gtnh": {
            "server": {"driver": {"config": {"container": {"image": "test"}}}},
            "rcon": {
            "host": "127.0.0.1",
            "port": rcon_server.server_port,
            "password": "test-rcon-password",
            "timeout": 5,
        }},
    }),
    encoding="utf-8",
)
config.CONFIG_PATH = Path(config_path)
from utils import runtime
runtime.RUNTIME_PATH = Path(config_path).parent / "runtime"
from app import create_app, serve_local_docs

from service.control_service import DockerGTNHControl
import socket
reader, writer = socket.socketpair()
listening = Event()

def stdout(self, since, *, follow=False):
    if follow:
        listening.set()
        yield from self._stdout_lines(iter(lambda: reader.recv(256), b""))

DockerGTNHControl.iter_stdout = stdout
application = create_app()
assert listening.wait(timeout=3)

if mode == "success":
    application.config["DOCS_ADDRESS"] = ("127.0.0.1", 0)
    with serve_local_docs(application) as docs:
        for path, expected in [
            ("/docs", 200), ("/api/v1/openapi.json", 200),
            ("/api/v1/health", 404), ("/api/v1/server/start", 404),
        ]:
            conn = HTTPConnection("127.0.0.1", docs.server_port, timeout=3)
            method = "POST" if path.endswith("start") else "GET"
            conn.request(method, path, headers={"Host": "127.0.0.1:8000"})
            reply = conn.getresponse()
            assert reply.status == expected, (path, reply.status)
            body = reply.read()
            if path == "/docs":
                assert b'"supportedSubmitMethods": []' in body
            if path.endswith(".json"):
                assert "/api/v1/health" in json.loads(body)["paths"]
            conn.close()
    client = application.test_client()
    assert client.get("/docs", headers={"Host": "127.0.0.1:8001"}).status_code == 404
if mode == "snapshot":
    application.extensions["core"].listener.sync = lambda: None
    application.extensions["core"].snapshot.monitor = SimpleNamespace(
        submit=lambda send, metadata: send("a" * 32)
    )
    application.extensions["core"].control = SimpleNamespace(
        status=lambda: {"ready": True, "message": "服务运行且 RCON 可用"},
        maintenance_window=nullcontext,
    )
if mode != "success":
    # 公开配置仍是整数；测试用短截止时间减少等待。
    application.config["GTNH"]["rcon"]["timeout"] = 2.0
if server_kind == "werkzeug":
    from werkzeug.serving import make_server

    http_server = make_server("127.0.0.1", 0, application, threaded=True)
    http_task = gevent.spawn(http_server.serve_forever)
else:
    http_server = WSGIServer(
        ("127.0.0.1", 0), application, log=None, error_log=None, spawn=64
    )
    http_server.start()


def http_get(path, trace_id):
    connection = HTTPConnection("127.0.0.1", http_server.server_port, timeout=6)
    try:
        write = "/whitelist/add?" in path or "/snapshot/create" in path
        method = "POST" if write else "GET"
        connection.request(method, path, headers={"X-Trace-ID": trace_id})
        response = connection.getresponse()
        return (
            response.status,
            json.loads(response.read()),
            response.getheader("X-Trace-ID"),
        )
    finally:
        connection.close()


pending = gevent.spawn(http_get, request_path, "rcon-" + mode)
try:
    assert command_received.wait(timeout=4), "RCON command did not reach fake server"
    assert not pending.ready(), "RCON query finished before concurrency check"
    health = http_get("/api/v1/health", "health-" + mode)
    assert health == (
        200, {"code": 0, "message": "ok", "data": {"status": "ok"}}, "health-" + mode
    )
    assert not pending.ready(), "Health check waited for the RCON query to finish"
    if mode == "snapshot":
        status, body, _ = http_get(request_path, "duplicate")
        assert status == 200 and body["code"] == 1103
        assert body["message"] == "当前正在创建其他快照"
    release_reply.set()
    status, body, trace_id = pending.get(timeout=7)
    assert trace_id == "rcon-" + mode
    if mode == "snapshot":
        assert status == 202 and body["code"] == 0
        assert body["data"] == {"accepted": True}
    elif mode == "success":
        assert status == 200 and body["code"] == 0
        assert body["data"] == {
            "online_count": 1, "max_players": 20, "players": ["Steve"]
        }
    else:
        expected_status, expected_code = (
            (200, 1007) if mode == "write_timeout" else (200, 1004)
        )
        assert status == expected_status and body["code"] == expected_code
        assert body["data"] is None
    assert connection_closed.get(timeout=3) is True
    assert commands == [expected_command] and len(connections) == 1
    print(json.dumps({
        "mode": mode, "health_status": health[0], "rcon_status": status,
        "connection_closed": True,
    }))
finally:
    reader.close()
    writer.close()
    release_reply.set()
    pending.kill(block=True)
    if server_kind == "werkzeug":
        http_task.kill(block=True)
        http_server.server_close()
    else:
        http_server.stop(timeout=1)
    for connection in connections:
        connection.close()
    rcon_server.stop(timeout=1)
"""


@pytest.mark.parametrize(
    ("mode", "status"),
    [("success", 200), ("snapshot", 202), ("timeout", 200), ("write_timeout", 200)],
)
@pytest.mark.parametrize("server_kind", ["gevent", "werkzeug"])
def test_gevent_serves_health_during_rcon_and_closes_connection(
    tmp_path, mode, status, server_kind
):
    project_root = Path(__file__).resolve().parents[1]
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("APP_", "GTNH_", "RCON_", "HEALTH_CHECK_", "LOG_"))
    }
    environment.update(
        PYTHONPATH=str(project_root / "src"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        LOG_DIR="",
        LOG_LEVEL="ERROR",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-u",
            "-c",
            _CHILD_SCRIPT,
            mode,
            str(tmp_path / "gevent-config.yaml"),
            server_kind,
        ],
        cwd=project_root,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {
        "mode": mode,
        "health_status": 200,
        "rcon_status": status,
        "connection_closed": True,
    }
