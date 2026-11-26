from uuid import UUID

from flask_smorest import Blueprint
from marshmallow import Schema, fields

from common.http.api_response import ok
from common.http.schemas import ApiResponseSchema
from health_check.schemas import HealthCheckResponseSchema


def test_health_and_request_trace_ids(client):
    first = client.get("/health", headers={"X-Trace-ID": "untrusted"})
    second = client.get("/health")
    assert first.status_code == 200
    body = first.get_json()
    assert body["code"] == 0
    assert body["message"] == "ok"
    assert body["data"] == {"status": "ok"}
    assert HealthCheckResponseSchema().validate(body) == {}
    assert UUID(body["trace_id"]).hex == body["trace_id"]
    assert body["trace_id"] == first.headers["X-Trace-ID"]
    assert body["trace_id"] != second.get_json()["trace_id"]


def test_openapi_matches_health_response(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    spec = response.get_json()
    schema_ref = spec["paths"]["/health"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"]
    schema = spec["components"]["schemas"][schema_ref.rsplit("/", 1)[1]]
    assert set(schema["properties"]) == {"code", "message", "data", "trace_id"}
    assert "trace_id" in schema["required"]
    default_ref = spec["paths"]["/health"]["get"]["responses"]["default"]["$ref"]
    default_response = spec["components"]["responses"][default_ref.rsplit("/", 1)[1]]
    error_ref = default_response["content"]["application/json"]["schema"]["$ref"]
    error_schema = spec["components"]["schemas"][error_ref.rsplit("/", 1)[1]]
    assert set(error_schema["properties"]) == {"code", "message", "data", "trace_id"}


def test_http_errors_keep_envelope_and_protocol_headers(client):
    for path, method, status in [
        ("/missing", "GET", 404),
        ("/health", "POST", 405),
    ]:
        response = client.open(path, method=method)
        body = response.get_json()
        assert response.status_code == status
        assert body["code"] == status
        assert ApiResponseSchema().validate(body) == {}
        assert body["trace_id"] == response.headers["X-Trace-ID"]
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
    response = app.test_client().post("/validate", json={"count": "invalid"})
    assert response.status_code == 422
    body = response.get_json()
    assert body["code"] == 422
    assert body["data"]["errors"]["json"]["count"]
    assert body["trace_id"] == response.headers["X-Trace-ID"]


def test_unexpected_error_does_not_expose_details(app, monkeypatch):
    def broken_status():
        raise RuntimeError("private detail must stay out of response")

    monkeypatch.setattr("health_check.service.get_status", broken_status)
    app.config["PROPAGATE_EXCEPTIONS"] = False
    response = app.test_client().get("/health")
    body = response.get_json()
    assert response.status_code == 500
    assert body["code"] == 500
    assert body["message"] == "服务器内部错误"
    assert body["data"] is None
    assert "private detail" not in response.get_data(as_text=True)
    assert body["trace_id"] == response.headers["X-Trace-ID"]
