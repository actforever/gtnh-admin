from datetime import date, datetime

from common.http.api_response import error, fail, ok, page, unauthenticated
from common.http.schemas import ApiResponseSchema
from utils.trace_context import get_trace_id


def test_json_conversion_and_stable_request_trace(app):
    with app.test_request_context():
        payload = {"created": datetime(2026, 1, 2, 3, 4), "dates": (date(2026, 1, 2),)}
        body = ok(payload).get_json()
        assert body["data"] == {
            "created": "2026-01-02T03:04:00",
            "dates": ["2026-01-02"],
        }
        assert ApiResponseSchema().validate(body) == {}
        assert body["trace_id"] == get_trace_id()
        response, status = fail("invalid", code=1001, http=400, data=payload)
        assert status == 400
        assert response.get_json()["code"] == 1001
        assert response.get_json()["data"] == body["data"]
        assert response.get_json()["trace_id"] == body["trace_id"]


def test_dictionary_error_without_request_context():
    first = error(400, "invalid", {"date": date(2026, 1, 2)})
    second = error(400, "invalid")
    assert first["data"] == {"date": "2026-01-02"}
    assert first["trace_id"] != second["trace_id"]


def test_pagination_and_unauthenticated(app):
    with app.test_request_context():
        assert page([{"id": 1}], 1, 10, 1).get_json()["data"] == {
            "items": [{"id": 1}],
            "page": 1,
            "size": 10,
            "total": 1,
        }
        response, status = unauthenticated()
        assert status == 401
        assert response.get_json()["code"] == 401
