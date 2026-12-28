"""RCON 查询使用替身客户端验证，不连接真实 GTNH 服务端。"""

import json
import shutil
import subprocess
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest
from gevent import sleep
from mctools.errors import RCONAuthenticationError, RCONMalformedPacketError

from common.http.schemas import ApiResponseSchema
from service import rcon_service
from service.control_service import ControlConflict

PLAYERS_URL = "/api/v1/gtnh/rcon/list"


@pytest.fixture
def settings():
    return {
        "host": "configured-server",
        "port": 25576,
        "password": "private-rcon-password",
        "timeout": 7,
    }


@pytest.fixture
def fake_rcon(monkeypatch):
    state = SimpleNamespace(
        response="There are 2/20 players online:\nSteve, Alex",
        precheck=None,
        authenticated=True,
        failure=None,
        instances=[],
    )

    class FakeRCONClient:
        RAW = "raw"

        def __init__(self, host, **kwargs):
            self.host = host
            self.options = kwargs
            self.passwords = []
            self.commands = []
            self.closed = False
            state.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.closed = True

        def login(self, password):
            self.passwords.append(password)
            if state.failure and state.failure[0] == "login":
                raise state.failure[1]
            return state.authenticated

        def command(self, command):
            self.commands.append(command)
            if command == "whitelist list" and state.precheck is not None:
                return state.precheck
            if state.failure and state.failure[0] == "command":
                raise state.failure[1]
            return state.response

    monkeypatch.setattr(rcon_service, "RCONClient", FakeRCONClient)
    return state


@pytest.fixture
def configured_client(app, settings):
    app.config["GTNH"]["rcon"] = settings
    app.extensions["core"].listener.sync = lambda: None
    app.extensions["core"].snapshot.monitor = SimpleNamespace(
        submit=lambda send, metadata: send("a" * 32)
    )
    app.extensions["core"].control = SimpleNamespace(
        status=lambda: {"ready": True, "message": "服务运行且 RCON 可用"},
        maintenance_window=lambda **kwargs: nullcontext(),
    )
    return app.test_client()


@pytest.mark.parametrize(
    ("response", "players", "maximum"),
    [
        ("There are 2/20 players online:\nSteve, Alex", ["Steve", "Alex"], 20),
        ("There are 2/20 players online:Steve, Alex", ["Steve", "Alex"], 20),
        (
            "There are 2 of a max of 20 players online: Steve, Alex",
            ["Steve", "Alex"],
            20,
        ),
        ("There are 0/20 players online:\n", [], 20),
        ("There are 0 of a max of 20 players online:", [], 20),
        (
            "\n§aThere are 2/20 players online:§r\n\n §bSteve§r, Alex \n",
            ["Steve", "Alex"],
            20,
        ),
        ("There are 2/1 players online: Steve, Alex", ["Steve", "Alex"], 1),
    ],
)
def test_list_response_is_structured(settings, fake_rcon, response, players, maximum):
    fake_rcon.response = response
    assert rcon_service.get_online_players(settings) == {
        "online_count": len(players),
        "max_players": maximum,
        "players": players,
    }
    connection = fake_rcon.instances[0]
    assert connection.host == "configured-server"
    assert connection.options == {"port": 25576, "timeout": 7, "format_method": "raw"}
    assert connection.passwords == ["private-rcon-password"]
    assert connection.commands == ["list"]
    assert connection.closed


@pytest.mark.parametrize(
    "response",
    [
        "",
        "Unknown command. Try /help",
        "There are 2/20 players online: Steve",
        "There are 0/20 players online: Steve",
        "There are 2/20 players online: Steve, Steve",
        "There are 1/20 players online: invalid-name",
        "There are 1/20 players online: PlayerNameTooLong123",
        "There are 1/20 players online: Steve\nUnexpected output",
    ],
)
def test_invalid_list_output_is_not_reported_as_success(settings, fake_rcon, response):
    fake_rcon.response = response
    with pytest.raises(rcon_service.RconResponseError):
        rcon_service.get_online_players(settings)
    assert fake_rcon.instances[0].closed


def test_empty_rcon_password_does_not_connect(settings, fake_rcon):
    settings["password"] = ""
    with pytest.raises(rcon_service.RconNotConfiguredError):
        rcon_service.get_online_players(settings)
    assert fake_rcon.instances == []


def test_players_endpoint_allows_anonymous_query_and_returns_trace(
    configured_client, fake_rcon
):
    response = configured_client.get(
        PLAYERS_URL, headers={"X-Trace-ID": "players-query"}
    )
    assert response.status_code == 200
    assert response.json == {
        "code": 0,
        "message": "ok",
        "data": {"online_count": 2, "max_players": 20, "players": ["Steve", "Alex"]},
    }
    assert ApiResponseSchema().validate(response.json) == {}
    assert response.headers["X-Trace-ID"] == "players-query"
    assert fake_rcon.instances[0].commands == ["list"]
    assert fake_rcon.instances[0].closed


def test_unconfigured_endpoint_keeps_health_available(
    configured_client, settings, fake_rcon
):
    settings["password"] = ""
    response = configured_client.get(PLAYERS_URL)
    assert response.status_code == 503
    assert response.json["code"] == 1001
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json["data"] is None
    assert fake_rcon.instances == []
    assert configured_client.get("/api/v1/health").status_code == 200


def test_rcon_login_rejection_closes_connection(configured_client, fake_rcon):
    fake_rcon.authenticated = False
    response = configured_client.get(PLAYERS_URL)
    assert response.status_code == 502
    assert response.json["code"] == 1002
    assert fake_rcon.instances[0].commands == []
    assert fake_rcon.instances[0].closed


@pytest.mark.parametrize(
    ("stage", "exception", "status", "business_code"),
    [
        ("login", TimeoutError("private upstream detail"), 504, 1004),
        ("command", TimeoutError("private upstream detail"), 504, 1004),
        ("login", ConnectionRefusedError("private upstream detail"), 502, 1003),
        ("command", ConnectionResetError("private upstream detail"), 502, 1003),
        ("command", RCONAuthenticationError("private upstream detail"), 502, 1002),
    ],
)
def test_rcon_failures_are_translated_and_connection_closed(
    configured_client, fake_rcon, stage, exception, status, business_code
):
    fake_rcon.failure = (stage, exception)
    response = configured_client.get(
        PLAYERS_URL, headers={"X-Trace-ID": "failed-query"}
    )
    assert response.status_code == status
    assert response.json["code"] == business_code
    if business_code == 1003:
        assert response.json["message"] == "无法建立 RCON 连接"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json["data"] is None
    assert ApiResponseSchema().validate(response.json) == {}
    assert response.headers["X-Trace-ID"] == "failed-query"
    assert "private upstream detail" not in response.get_data(as_text=True)
    assert "private-rcon-password" not in response.get_data(as_text=True)
    assert fake_rcon.instances[0].closed
    assert len(fake_rcon.instances) == 1


def test_unrecognized_response_returns_gateway_error(configured_client, fake_rcon):
    fake_rcon.response = "private unsupported server response"
    response = configured_client.get(PLAYERS_URL)
    assert response.status_code == 502
    assert response.json["code"] == 1005
    assert response.json["data"] is None
    assert "private unsupported" not in response.get_data(as_text=True)


def test_players_openapi_describes_public_payload_and_failures(client):
    spec = client.get("/api/v1/openapi.json").get_json()

    def resolve(node):
        if "$ref" not in node:
            return node
        result = spec
        for key in node["$ref"].split("/")[1:]:
            result = result[key]
        return result

    operation = spec["paths"][PLAYERS_URL]["get"]
    assert not operation.get("security")
    assert not spec.get("security")
    success = resolve(operation["responses"]["200"])
    envelope = resolve(success["content"]["application/json"]["schema"])
    data = resolve(envelope["properties"]["data"])
    assert set(data["properties"]) == {"online_count", "max_players", "players"}
    assert set(data["required"]) == {"online_count", "max_players", "players"}
    assert resolve(data["properties"]["players"])["type"] == "array"
    for status in ("200", "502", "503", "504"):
        response = resolve(operation["responses"][status])
        assert "X-Trace-ID" in response["headers"]


def test_legacy_players_route_is_removed(configured_client, fake_rcon):
    assert configured_client.get("/api/v1/gtnh/players").status_code == 404
    assert fake_rcon.instances == []


def test_info_authenticates_without_sending_a_command(configured_client, fake_rcon):
    response = configured_client.get("/api/v1/gtnh/rcon/info")
    assert response.status_code == 200
    assert response.json["code"] == 0
    assert response.headers["Cache-Control"] == "no-store"
    data = response.json["data"]
    assert set(data) == {"healthy", "elapsed_ms"}
    assert data["healthy"] is True
    assert isinstance(data["elapsed_ms"], float)
    assert data["elapsed_ms"] >= 0
    connection = fake_rcon.instances[0]
    assert connection.passwords == ["private-rcon-password"]
    assert connection.commands == []
    assert connection.closed


def test_info_rejected_login_is_not_reported_as_connected(configured_client, fake_rcon):
    fake_rcon.authenticated = False
    response = configured_client.get("/api/v1/gtnh/rcon/info")
    assert response.status_code == 502
    assert response.json["code"] == 1002
    assert response.json["data"] is None
    assert fake_rcon.instances[0].commands == []
    assert fake_rcon.instances[0].closed


@pytest.mark.parametrize("suffix", ["whitelist", "whitelist/list"])
@pytest.mark.parametrize(
    ("output", "players"),
    [
        (
            "There are 2 (out of 10 seen) whitelisted players:\nSteve, Alex",
            ["Steve", "Alex"],
        ),
        (
            "There are 2 (out of 10 seen) whitelisted players: Steve and Alex",
            ["Steve", "Alex"],
        ),
        (
            "There are 3 (out of 10 seen) whitelisted players: Steve, Alex and Bob",
            ["Steve", "Alex", "Bob"],
        ),
        ("There are 0 (out of 10 seen) whitelisted players:\n", []),
    ],
)
def test_whitelist_query_aliases_return_players(
    configured_client, fake_rcon, suffix, output, players
):
    fake_rcon.response = output
    response = configured_client.get(f"/api/v1/gtnh/rcon/{suffix}")
    assert response.status_code == 200
    assert response.json["code"] == 0
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json["data"] == {"count": len(players), "players": players}
    assert fake_rcon.instances[0].commands == ["whitelist list"]
    assert fake_rcon.instances[0].closed


@pytest.mark.parametrize(
    "output",
    [
        "Unsupported whitelist response",
        "There are 2 (out of 10 seen) whitelisted players: Steve",
        "There are 2 (out of 10 seen) whitelisted players: Steve, Steve",
    ],
)
def test_invalid_whitelist_output_is_rejected(configured_client, fake_rcon, output):
    fake_rcon.response = output
    response = configured_client.get("/api/v1/gtnh/rcon/whitelist")
    assert response.status_code == 502
    assert response.json["code"] == 1005
    assert fake_rcon.instances[0].closed


def _precheck(action, name="Steve"):
    if action == "add":
        return "There are no whitelisted players"
    return f"There are 1 whitelisted players: {name}"


@pytest.mark.parametrize("action", ["add", "remove"])
def test_whitelist_already_satisfied_skips_write(configured_client, fake_rcon, action):
    add = action == "add"
    fake_rcon.precheck = _precheck("remove" if add else "add", "sTEVe")
    response = configured_client.post(
        f"/api/v1/gtnh/rcon/whitelist/{action}?player_name=Steve"
    )
    assert response.status_code == 200
    assert response.json == {
        "code": 0,
        "message": "Steve 已在白名单中，无需重复添加"
        if add
        else "Steve 不在白名单中，无需移除",
        "data": {
            "player_name": "Steve",
            "whitelisted": add,
            "changed": False,
            "response": "",
        },
    }
    assert fake_rcon.instances[0].commands == ["whitelist list"]


@pytest.mark.parametrize(
    "reply,code",
    [
        ("invalid", 1005),
        ("There are 2 whitelisted players: Steve", 1005),
        ("You do not have permission to use this command", 1006),
    ],
)
def test_whitelist_precheck_error_never_writes(
    configured_client, fake_rcon, reply, code
):
    fake_rcon.precheck = reply
    response = configured_client.post(
        "/api/v1/gtnh/rcon/whitelist/add?player_name=Steve"
    )
    assert response.status_code == 502 and response.json["code"] == code
    assert fake_rcon.instances[0].commands == ["whitelist list"]


def test_concurrent_add_is_not_a_new_change(configured_client, fake_rcon):
    fake_rcon.precheck = _precheck("add")
    fake_rcon.response = "Player is already whitelisted"
    response = configured_client.post(
        "/api/v1/gtnh/rcon/whitelist/add?player_name=Steve"
    )
    assert response.status_code == 200
    assert response.json["data"]["changed"] is False
    assert response.json["data"]["whitelisted"] is True
    assert fake_rcon.instances[0].commands == ["whitelist list", "whitelist add Steve"]


@pytest.mark.parametrize(
    ("action", "reply", "whitelisted"),
    [
        ("add", "Added Steve to the whitelist", True),
        ("remove", "Removed Steve from the whitelist", False),
    ],
)
@pytest.mark.parametrize("player_name", ["Steve", "Aurenic", "A", "Ab"])
def test_whitelist_write_executes_once_and_returns_server_reply(
    configured_client, fake_rcon, action, reply, whitelisted, player_name
):
    fake_rcon.precheck = _precheck(action, player_name)
    reply = reply.replace("Steve", player_name)
    fake_rcon.response = reply
    response = configured_client.post(
        f"/api/v1/gtnh/rcon/whitelist/{action}",
        query_string={"player_name": player_name},
    )
    assert response.status_code == 200
    assert response.json["code"] == 0
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json["data"] == {
        "player_name": player_name,
        "whitelisted": whitelisted,
        "changed": True,
        "response": reply,
    }
    assert response.json["message"] == (
        f"已将 {player_name} 加入白名单"
        if action == "add"
        else f"已将 {player_name} 移出白名单"
    )
    assert len(fake_rcon.instances) == 1
    assert fake_rcon.instances[0].commands == [
        "whitelist list",
        f"whitelist {action} {player_name}",
    ]
    assert fake_rcon.instances[0].closed


@pytest.mark.parametrize(
    ("player_name", "reply"),
    [
        ("Steve", "Could not remove Steve from the whitelist"),
        ("Steve", "Could not remove steve from the whitelist."),
        ("Steve", "Player is not whitelisted"),
        ("A", "Could not remove A from the whitelist"),
        ("Ab", "Could not remove Ab from the whitelist"),
        ("Aurenic", "\n§cPlayer is not whitelisted.§r\n"),
    ],
)
def test_remove_absent_player_is_successful_without_retry(
    configured_client, fake_rcon, player_name, reply
):
    fake_rcon.precheck = _precheck("remove", player_name)
    fake_rcon.response = reply
    for attempt in range(2):
        response = configured_client.post(
            "/api/v1/gtnh/rcon/whitelist/remove",
            query_string={"player_name": player_name},
            headers={"X-Trace-ID": f"remove-absent-{attempt}"},
        )
        assert response.status_code == 200
        assert response.json == {
            "code": 0,
            "message": f"{player_name} 不在白名单中，无需移除",
            "data": {
                "player_name": player_name,
                "whitelisted": False,
                "changed": False,
                "response": reply,
            },
        }
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Trace-ID"] == f"remove-absent-{attempt}"
        assert len(fake_rcon.instances) == attempt + 1
        assert fake_rcon.instances[-1].commands == [
            "whitelist list",
            f"whitelist remove {player_name}",
        ]
        assert fake_rcon.instances[-1].closed


@pytest.mark.parametrize("action", ["add", "remove"])
@pytest.mark.parametrize(
    "query",
    [
        {},
        {"player_name": ""},
        {"player_name": "invalid-name"},
        {"player_name": "PlayerNameTooLong123"},
        {"player_name": "Steve\nstop"},
        {"player_name": "Aurenic\n"},
        {"player_name": "Aurenic\r\n"},
        {"player_name": "滚木"},
        {"player_name": "Steve", "command": "stop"},
    ],
)
def test_whitelist_write_rejects_invalid_query_before_connecting(
    configured_client, fake_rcon, action, query
):
    response = configured_client.post(
        f"/api/v1/gtnh/rcon/whitelist/{action}", query_string=query
    )
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert fake_rcon.instances == []
    assert response.json["code"] == 422
    assert response.json["data"]["errors"]["query"]
    message = response.json["message"]
    if query.get("player_name") == "滚木":
        verb = "加入" if action == "add" else "移出"
        assert message == f"无法将 滚木 {verb}白名单"
    elif "command" in query:
        assert message == "白名单操作只接受 player_name 参数"
    elif not query.get("player_name"):
        assert message == "请提供玩家名"
    else:
        assert message.startswith("玩家名须为")


@pytest.mark.parametrize("action", ["add", "remove"])
@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT"])
def test_whitelist_writes_reject_other_http_methods_without_connecting(
    configured_client, fake_rcon, action, method
):
    response = configured_client.open(
        f"/api/v1/gtnh/rcon/whitelist/{action}?player_name=Steve", method=method
    )
    assert response.status_code == 405
    assert response.headers["Cache-Control"] == "no-store"
    assert fake_rcon.instances == []


@pytest.mark.parametrize("action", ["add", "remove"])
def test_whitelist_write_login_failure_never_sends_command(
    configured_client, fake_rcon, action
):
    fake_rcon.authenticated = False
    fake_rcon.precheck = _precheck(action)
    response = configured_client.post(
        f"/api/v1/gtnh/rcon/whitelist/{action}", query_string={"player_name": "Steve"}
    )
    assert response.status_code == 502
    assert response.json["code"] == 1002
    assert response.headers["Cache-Control"] == "no-store"
    assert len(fake_rcon.instances) == 1
    assert fake_rcon.instances[0].commands == []
    assert fake_rcon.instances[0].closed


@pytest.mark.parametrize(
    "exception",
    [
        TimeoutError("private upstream detail"),
        ConnectionResetError("private upstream detail"),
        RCONMalformedPacketError("private upstream detail"),
    ],
)
@pytest.mark.parametrize("action", ["add", "remove"])
def test_whitelist_write_transport_failure_has_unknown_result_and_no_retry(
    configured_client, fake_rcon, action, exception
):
    fake_rcon.failure = ("command", exception)
    fake_rcon.precheck = _precheck(action)
    response = configured_client.post(
        f"/api/v1/gtnh/rcon/whitelist/{action}", query_string={"player_name": "Steve"}
    )
    assert response.status_code == 502
    assert response.json["code"] == 1007
    assert response.json["data"] is None
    assert response.headers["Cache-Control"] == "no-store"
    assert "private upstream detail" not in response.get_data(as_text=True)
    assert len(fake_rcon.instances) == 1
    assert fake_rcon.instances[0].commands == [
        "whitelist list",
        f"whitelist {action} Steve",
    ]
    assert fake_rcon.instances[0].closed


@pytest.mark.parametrize(
    ("action", "reply"),
    [
        ("add", "Could not add Steve to the whitelist"),
        ("add", "§cCould not add steve to the whitelist."),
        ("add", "Player is not whitelisted"),
        ("add", "You do not have permission to use this command"),
        ("remove", "You do not have permission to use this command"),
        ("add", "Unknown command. Try /help for a list of commands"),
        ("remove", "Unknown command. Try /help for a list of commands"),
        ("remove", "Player is already whitelisted"),
    ],
)
def test_whitelist_explicit_rejection_is_distinct_from_unknown_result(
    configured_client, fake_rcon, action, reply
):
    fake_rcon.response = reply
    fake_rcon.precheck = _precheck(action)
    response = configured_client.post(
        f"/api/v1/gtnh/rcon/whitelist/{action}", query_string={"player_name": "Steve"}
    )
    assert response.status_code == 502
    assert response.json["code"] == 1006
    if "Could not add" in reply:
        assert response.json["message"] == "无法将 Steve 加入白名单"
    else:
        assert response.json["message"] == "服务端拒绝白名单修改"
    assert len(fake_rcon.instances) == 1
    assert fake_rcon.instances[0].commands == [
        "whitelist list",
        f"whitelist {action} Steve",
    ]
    assert fake_rcon.instances[0].closed


@pytest.mark.parametrize(
    ("action", "reply"),
    [
        ("add", ""),
        ("add", "private unsupported server response"),
        ("add", "Added Alex to the whitelist"),
        ("add", "Could not add Alex to the whitelist"),
        ("remove", ""),
        ("remove", "private unsupported server response"),
        ("remove", "Removed Alex from the whitelist"),
        ("remove", "Could not remove Alex from the whitelist"),
        ("remove", "Player is not whitelisted but command failed"),
    ],
)
def test_unrecognized_whitelist_write_reply_is_uncertain(
    configured_client, fake_rcon, action, reply
):
    fake_rcon.response = reply
    fake_rcon.precheck = _precheck(action)
    response = configured_client.post(
        f"/api/v1/gtnh/rcon/whitelist/{action}", query_string={"player_name": "Steve"}
    )
    assert response.status_code == 502
    assert response.json["code"] == 1007
    assert response.json["data"] is None
    assert len(fake_rcon.instances) == 1
    assert fake_rcon.instances[0].commands == [
        "whitelist list",
        f"whitelist {action} Steve",
    ]
    assert fake_rcon.instances[0].closed


@pytest.mark.parametrize(
    "function_name", ["add_whitelist_player", "remove_whitelist_player"]
)
@pytest.mark.parametrize("player_name", ["Steve;stop", "Steve\n", None, 123])
def test_service_rejects_invalid_player_names_before_connecting(
    settings, fake_rcon, function_name, player_name
):
    operation = getattr(rcon_service, function_name)
    with pytest.raises(rcon_service.RconInvalidPlayerError):
        operation(settings, player_name)
    assert fake_rcon.instances == []


def test_rcon_openapi_lists_info_and_whitelist_queries(client):
    spec = client.get("/api/v1/openapi.json").get_json()
    assert "/api/v1/gtnh/players" not in spec["paths"]
    paths = {
        f"/api/v1/gtnh/rcon/{suffix}"
        for suffix in (
            "list",
            "info",
            "whitelist",
            "whitelist/list",
            "whitelist/add",
            "whitelist/remove",
        )
    }
    assert paths <= set(spec["paths"])
    for path in paths:
        method = "post" if path.endswith(("/add", "/remove")) else "get"
        assert method in spec["paths"][path]
        trace_parameter = next(
            entry
            for entry in spec["paths"][path]["parameters"]
            if entry["in"] == "header" and entry["name"] == "X-Trace-ID"
        )
        assert trace_parameter["schema"]["type"] == "string"
        assert not trace_parameter.get("required", False)
    for action in ("add", "remove"):
        operation = spec["paths"][f"/api/v1/gtnh/rcon/whitelist/{action}"]["post"]
        player_parameter = next(
            entry
            for entry in operation["parameters"]
            if entry["in"] == "query" and entry["name"] == "player_name"
        )
        assert player_parameter["required"]
        assert player_parameter["schema"]["type"] == "string"
        assert "422" in operation["responses"]
        assert "502" in operation["responses"]


@pytest.mark.parametrize("action", ["add", "remove"])
def test_whitelist_options_does_not_execute_write(configured_client, fake_rcon, action):
    response = configured_client.open(
        f"/api/v1/gtnh/rcon/whitelist/{action}?player_name=Steve", method="OPTIONS"
    )
    assert response.status_code == 200
    assert fake_rcon.instances == []


def test_player_name_openapi_patterns_work_in_javascript(client):
    node = shutil.which("node")
    if node is None:
        pytest.skip("JavaScript 正则回归需要本地 Node.js")
    spec = client.get("/api/v1/openapi.json").get_json()
    patterns = [
        next(
            parameter["schema"]["pattern"]
            for parameter in spec["paths"][f"/api/v1/gtnh/rcon/whitelist/{action}"][
                "post"
            ]["parameters"]
            if parameter["name"] == "player_name"
        )
        for action in ("add", "remove")
    ]
    patterns.extend(
        spec["components"]["schemas"][name]["properties"]["players"]["items"]["pattern"]
        for name in ("OnlinePlayers", "Whitelist")
    )
    cases = [
        ("Aurenic", True),
        ("A", True),
        ("Ab", True),
        ("A" * 16, True),
        ("Player_123", True),
        ("", False),
        ("A" * 17, False),
        ("invalid-name", False),
        ("玩家", False),
        (" Aurenic", False),
        ("Aurenic ", False),
        ("Aurenic\n", False),
        ("Aurenic\r\n", False),
        ("Aurenic\u2028", False),
        ("Aurenic\u2029", False),
    ]
    result = subprocess.run(
        [
            node,
            "-e",
            """
const assert = require("node:assert/strict");
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
for (const pattern of input.patterns) {
    for (const [name, valid] of input.cases) {
        assert.equal(new RegExp(pattern).test(name), valid,
                     JSON.stringify({pattern, name}));
    }
}
""",
        ],
        input=json.dumps({"patterns": patterns, "cases": cases}),
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("path", "stage", "status", "code"),
    [
        (PLAYERS_URL, "login", 504, 1004),
        (PLAYERS_URL, "command", 504, 1004),
        ("/api/v1/gtnh/rcon/info", "login", 504, 1004),
        ("/api/v1/gtnh/rcon/whitelist/add", "login", 504, 1004),
        ("/api/v1/gtnh/rcon/whitelist/add", "command", 504, 1004),
        ("/api/v1/gtnh/rcon/whitelist/remove", "command", 504, 1004),
    ],
)
def test_rcon_deadline_closes_connection_without_retry(
    configured_client, settings, fake_rcon, monkeypatch, path, stage, status, code
):
    settings["timeout"] = 0.01
    original = getattr(rcon_service.RCONClient, stage)

    def delayed(self, *args):
        result = original(self, *args)
        sleep(1)
        return result

    monkeypatch.setattr(rcon_service.RCONClient, stage, delayed)
    method = "POST" if path.endswith(("/add", "/remove")) else "GET"
    response = configured_client.open(
        path, method=method, query_string={"player_name": "Aurenic"}
    )
    assert response.status_code == status
    assert response.json["code"] == code
    assert response.headers["Cache-Control"] == "no-store"
    assert len(fake_rcon.instances) == 1
    connection = fake_rcon.instances[0]
    assert connection.closed
    assert len(connection.commands) == (1 if stage == "command" else 0)


def test_rcon_info_matches_schema_and_hides_target_details(
    configured_client, fake_rcon
):
    from schemas import RconInfoResponseSchema

    response = configured_client.get("/api/v1/gtnh/rcon/info")
    assert set(response.json["data"]) == {"healthy", "elapsed_ms"}
    assert response.json["data"]["healthy"] is True
    assert "configured-server" not in response.text
    assert RconInfoResponseSchema().validate(response.json) == {}
    for path in (
        "/api/v1/gtnh/rcon/status",
        "/api/v1/rcon/info",
        "/api/v1/rcon/list",
        "/api/v1/rcon/backup/start",
    ):
        assert configured_client.get(path).status_code == 404


SNAPSHOT_URL = "/api/v1/gtnh/snapshot/create"


@pytest.mark.parametrize(
    ("reply", "status", "code", "accepted"),
    [
        ("§aRcon launched a manual backup!§r", 202, 0, True),
        ("Backup in progress!", 202, 0, False),
        ("You do not have permission to use this command", 502, 1006, None),
        ("Unknown command. Try /help for a list of commands.", 502, 1006, None),
        ("Rcon launched a manual backup! unexpected", 502, 1007, None),
        ("", 502, 1007, None),
        (None, 502, 1007, None),
    ],
)
def test_snapshot_create(configured_client, fake_rcon, reply, status, code, accepted):
    fake_rcon.response = reply
    if reply is None:
        fake_rcon.failure = ("command", TimeoutError())
    result = configured_client.post(SNAPSHOT_URL)
    assert result.status_code == status
    assert result.json["code"] == code
    assert result.json["data"] == ({"accepted": accepted} if code == 0 else None)
    if code == 0:
        assert result.json["message"] == (
            "开始创建快照" if accepted else "当前正在创建其他快照"
        )
    assert "白名单" not in result.json["message"]
    assert result.headers["Cache-Control"] == "no-store"
    assert len(fake_rcon.instances) == 1
    assert fake_rcon.instances[0].commands == ["backup start " + "a" * 32]
    assert fake_rcon.instances[0].closed


@pytest.mark.parametrize("value", [" ", None, 3, "x" * 81])
def test_snapshot_create_invalid_name(configured_client, fake_rcon, value):
    result = configured_client.post(SNAPSHOT_URL, json={"display_name": value})
    assert result.status_code == 422
    assert not fake_rcon.instances


def test_snapshot_command_internal_name(settings, fake_rcon):
    fake_rcon.response = "Rcon launched a manual backup!"
    name = "a" * 32
    assert rcon_service.create_snapshot(settings, name)["accepted"]
    assert fake_rcon.instances[0].commands == ["backup start " + name]
    with pytest.raises(rcon_service.RconCommandRejectedError):
        rcon_service.create_snapshot(settings, "../world")
    assert len(fake_rcon.instances) == 1


def test_snapshot_create_rejects_external_commands(configured_client, fake_rcon):
    for method in ("GET", "HEAD"):
        assert configured_client.open(SNAPSHOT_URL, method=method).status_code == 405
    assert configured_client.post(SNAPSHOT_URL + "?name=evil").status_code == 400
    assert (
        configured_client.post(SNAPSHOT_URL, json={"command": "stop"}).status_code
        == 422
    )
    assert not fake_rcon.instances
    configured_client.application.extensions["core"].control.status = lambda: {
        "ready": False,
        "message": "服务进程正在运行，但RCON 不可用",
    }
    result = configured_client.post(SNAPSHOT_URL)
    assert result.status_code == 409 and result.json["code"] == 1103
    assert not fake_rcon.instances
    configured_client.application.extensions["core"].control.status = lambda: {
        "ready": True,
        "message": "服务运行且 RCON 可用",
    }
    fake_rcon.failure = ("login", TimeoutError())
    result = configured_client.post(SNAPSHOT_URL)
    assert result.status_code == 504 and not fake_rcon.instances[0].commands


def test_snapshot_create_waits_for_lifecycle_maintenance(configured_client, fake_rcon):
    @contextmanager
    def locked():
        raise ControlConflict("服务生命周期正在维护，请稍后再试")
        yield

    configured_client.application.extensions["core"].control.maintenance_window = locked
    result = configured_client.post(SNAPSHOT_URL)
    assert result.status_code == 409 and result.json["code"] == 1103
    assert not fake_rcon.instances
