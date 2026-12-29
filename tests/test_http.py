from uuid import UUID

from flask_smorest import Blueprint
from marshmallow import Schema, fields

from app import create_app
from common.http.api_response import ok
from common.http.schemas import ApiResponseSchema
from health_check.schemas import HealthCheckResponseSchema


def test_health_and_request_trace_ids(client):
    first = client.get("/api/v1/health")
    second = client.get("/api/v1/health")
    assert first.status_code == 200
    body = first.get_json()
    assert body["code"] == 0
    assert body["message"] == "ok"
    assert body["data"] == {"status": "ok"}
    assert set(body) == {"code", "message", "data"}
    assert HealthCheckResponseSchema().validate(body) == {}
    trace_id = first.headers["X-Trace-ID"]
    assert UUID(trace_id).hex == trace_id
    assert trace_id != second.headers["X-Trace-ID"]


def test_legacy_urls_are_not_registered(client):
    for path in ("/health", "/openapi.json", "/api/v1/docs"):
        response = client.get(path)
        assert response.status_code == 404
        assert ApiResponseSchema().validate(response.get_json()) == {}


def test_openapi_matches_health_response(client):
    response = client.get("/api/v1/openapi.json")
    assert response.status_code == 200
    spec = response.get_json()
    assert all(path.startswith("/api/v1/") for path in spec["paths"])

    def resolve(node):
        if "$ref" not in node:
            return node
        result = spec
        for key in node["$ref"].split("/")[1:]:
            result = result[key]
        return result

    operation = spec["paths"]["/api/v1/health"]["get"]
    request_header = next(
        parameter
        for parameter in operation["parameters"]
        if parameter["in"] == "header" and parameter["name"] == "X-Trace-ID"
    )
    assert not request_header.get("required", False)
    assert request_header["schema"]["type"] == "string"
    assert request_header["description"]
    for status in ("200", "default"):
        documented_response = resolve(operation["responses"][status])
        schema = resolve(documented_response["content"]["application/json"]["schema"])
        assert set(schema["properties"]) == {"code", "message", "data"}
        assert "trace_id" not in schema.get("required", [])
        response_header = resolve(documented_response["headers"]["X-Trace-ID"])
        assert response_header["schema"]["type"] == "string"
        assert response_header["description"]


def test_http_errors_keep_envelope_and_protocol_headers(client):
    for path, method, status in [
        ("/missing", "GET", 404),
        ("/api/v1/health", "POST", 405),
    ]:
        trace_id = f"upstream-error-{status}"
        response = client.open(path, method=method, headers={"X-Trace-ID": trace_id})
        body = response.get_json()
        assert response.status_code == status
        assert body["code"] == status
        assert ApiResponseSchema().validate(body) == {}
        assert set(body) == {"code", "message", "data"}
        assert response.headers["X-Trace-ID"] == trace_id
        if status == 405:
            assert "GET" in response.headers["Allow"]


def test_validation_errors_are_wrapped(app):
    class InputSchema(Schema):
        count = fields.Integer(required=True)

    bp = Blueprint("validation_test", __name__)

    @bp.route("/validate", methods=["POST"])
    @bp.arguments(InputSchema)
    def validate_input(arguments):
        return ok(arguments)

    app.register_blueprint(bp)
    response = app.test_client().post(
        "/validate",
        json={"count": "invalid"},
        headers={"X-Trace-ID": "validation-422"},
    )
    assert response.status_code == 422
    body = response.get_json()
    assert body["code"] == 422
    assert body["data"]["errors"]["json"]["count"]
    assert "trace_id" not in body
    assert response.headers["X-Trace-ID"] == "validation-422"


def test_unexpected_error_does_not_expose_details(app, monkeypatch):
    def broken_status():
        raise RuntimeError("private detail must stay out of response")

    monkeypatch.setattr("health_check.service.get_status", broken_status)
    app.config["PROPAGATE_EXCEPTIONS"] = False
    response = app.test_client().get("/api/v1/health")
    body = response.get_json()
    assert response.status_code == 500
    assert body["code"] == 500
    assert body["message"] == "服务器内部错误"
    assert body["data"] is None
    assert "private detail" not in response.get_data(as_text=True)
    assert "trace_id" not in body
    trace_id = response.headers["X-Trace-ID"]
    assert UUID(trace_id).hex == trace_id


def test_enabled_documentation_exposes_ui_and_api_schema(client):
    response = client.get("/docs")
    assert response.status_code == 200
    assert response.mimetype == "text/html"
    assert "/api/v1/openapi.json" in response.get_data(as_text=True)
    spec_response = client.get("/api/v1/openapi.json")
    assert spec_response.status_code == 200
    paths = set(spec_response.get_json()["paths"])
    assert {
        "/api/v1/health",
        "/api/v1/rcon/list",
        "/api/v1/server/status",
        "/api/v1/snapshot/list",
    } <= paths
    assert not any(path.startswith("/api/v1/gtnh/") for path in paths)
    for route in ("server/status", "snapshot/list", "rcon/list"):
        assert client.get("/api/v1/gtnh/" + route).status_code == 404
    assert client.post("/api/v1/gtnh/snapshot/create").status_code == 404


def test_disabled_documentation_keeps_api_routes_available(monkeypatch):
    monkeypatch.setenv("APP_DOCS_ENABLED", "false")
    client = create_app().test_client()
    for path in ("/docs", "/api/v1/openapi.json"):
        response = client.get(path)
        assert response.status_code == 404
        assert ApiResponseSchema().validate(response.get_json()) == {}
    assert client.get("/api/v1/health").status_code == 200
    players = client.get("/api/v1/rcon/list")
    assert players.status_code in {502, 504}
    assert players.get_json()["code"] in {1002, 1003, 1004}
