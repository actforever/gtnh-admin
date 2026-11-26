"""统一 API 响应结构。"""

from datetime import date, datetime
from typing import Any

from flask import Response, jsonify

from utils.trace_context import get_trace_id


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def error(code: int, message: str, data: dict | None = None) -> dict:
    return {
        "code": code,
        "message": message,
        "data": _json_safe(data),
        "trace_id": get_trace_id(),
    }


def ok(data: dict | None = None, code: int = 0, message: str = "ok") -> Response:
    return jsonify(
        {
            "code": code,
            "message": message,
            "data": _json_safe(data),
            "trace_id": get_trace_id(),
        }
    )


def fail(
    message: str, code: int = 400, http: int = 400, data: dict | None = None
) -> tuple[Response, int]:
    return jsonify(error(code, message, data)), http


def unauthenticated() -> tuple[Response, int]:
    return fail("未认证或凭据无效", code=401, http=401)


def page(items: list, page_number: int, size: int, total: int) -> Response:
    return ok({"items": items, "page": page_number, "size": size, "total": total})
