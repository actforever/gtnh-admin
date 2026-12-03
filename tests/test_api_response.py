from datetime import date, datetime

from common.http.api_response import error, fail, ok, page, unauthenticated
from common.http.schemas import ApiResponseSchema


def test_json_conversion_and_response_fields(app):
    with app.test_request_context():
        payload = {"created": datetime(2026, 1, 2, 3, 4), "dates": (date(2026, 1, 2),)}
        body = ok(payload).get_json()
        assert body["data"] == {
            "created": "2026-01-02T03:04:00",
            "dates": ["2026-01-02"],
        }
        assert ApiResponseSchema().validate(body) == {}
        assert set(body) == {"code", "message", "data"}
        response, status = fail("invalid", code=1001, http=400, data=payload)
        assert status == 400
        assert response.get_json()["code"] == 1001
        assert response.get_json()["data"] == body["data"]
        assert set(response.get_json()) == {"code", "message", "data"}


def test_dictionary_error_without_request_context():
    first = error(400, "invalid", {"date": date(2026, 1, 2)})
    second = error(400, "invalid")
    assert first["data"] == {"date": "2026-01-02"}
    assert set(first) == {"code", "message", "data"}
    assert second == {"code": 400, "message": "invalid", "data": None}


def test_pagination_and_unauthenticated(app):
    with app.test_request_context():
        body = page([{"id": 1}], 1, 10, 1).get_json()
        assert set(body) == {"code", "message", "data"}
        assert body["data"] == {
            "items": [{"id": 1}],
            "page": 1,
            "size": 10,
            "total": 1,
        }
        response, status = unauthenticated()
        assert status == 401
        assert response.get_json()["code"] == 401
        assert set(response.get_json()) == {"code", "message", "data"}
