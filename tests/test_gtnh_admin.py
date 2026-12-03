"""RCON 查询使用替身客户端验证，不连接真实 GTNH 服务端。"""

from types import SimpleNamespace

import pytest
from mctools.errors import RCONAuthenticationError

from common.http.schemas import ApiResponseSchema
from gtnh_admin.service import rcon_service

PLAYERS_URL = "/api/v1/gtnh/players"


@pytest.fixture
def settings():
    return {
        "rcon_host": "configured-server",
        "rcon_port": 25576,
        "rcon_password": "private-rcon-password",
        "rcon_timeout": 7,
    }


@pytest.fixture
def fake_rcon(monkeypatch):
    state = SimpleNamespace(
        response="There are 2/20 players online:\nSteve, Alex",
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
            if state.failure and state.failure[0] == "command":
                raise state.failure[1]
            return state.response

    monkeypatch.setattr(rcon_service, "RCONClient", FakeRCONClient)
    return state


@pytest.fixture
def configured_client(app, settings):
    app.config["GTNH"] = settings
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
    settings["rcon_password"] = ""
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
    settings["rcon_password"] = ""
    response = configured_client.get(PLAYERS_URL)
    assert response.status_code == 503
    assert response.json["code"] == 1001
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
