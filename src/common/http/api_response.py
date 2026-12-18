"""统一 API 响应结构和业务响应码。

正文中的 code 表示业务结果，通用业务码在本模块集中定义。
HTTP 状态码通过 fail 的 http 参数单独设置，使用标准库 HTTPStatus 表达。
业务成功码为 0，HTTP 状态可为 200 或任务接受时的 202；两者独立。
"""

from datetime import date, datetime
from http import HTTPStatus
from typing import Any

from flask import Response, jsonify

CODE_SUCCESS = 0
CODE_BAD_REQUEST = 400
CODE_UNAUTHENTICATED = 401

CODE_RCON_NOT_CONFIGURED = 1001
CODE_RCON_AUTHENTICATION_FAILED = 1002
CODE_RCON_CONNECTION_FAILED = 1003
CODE_RCON_TIMEOUT = 1004
CODE_RCON_INVALID_RESPONSE = 1005
CODE_RCON_COMMAND_REJECTED = 1006
CODE_RCON_WRITE_UNCERTAIN = 1007
CODE_RCON_INVALID_PLAYER = 1008

CODE_CONTROL_ENGINE_UNAVAILABLE = 1101
CODE_CONTROL_TARGET_NOT_FOUND = 1102
CODE_CONTROL_CONFLICT = 1103
CODE_CONTROL_TIMEOUT = 1104
CODE_CONTROL_UNCERTAIN = 1105

CODE_SNAPSHOT_NOT_CONFIGURED = 1201
CODE_SNAPSHOT_NOT_FOUND = 1202
CODE_SNAPSHOT_CONFLICT = 1203
CODE_SNAPSHOT_STORAGE = 1204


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
    }


def ok(
    data: dict | None = None, code: int = CODE_SUCCESS, message: str = "ok"
) -> Response:
    return jsonify(
        {
            "code": code,
            "message": message,
            "data": _json_safe(data),
        }
    )


def fail(
    message: str,
    code: int = CODE_BAD_REQUEST,
    http: int = HTTPStatus.BAD_REQUEST,
    data: dict | None = None,
) -> tuple[Response, int]:
    return jsonify(error(code, message, data)), http


def unauthenticated() -> tuple[Response, int]:
    return fail(
        "未认证或凭据无效", code=CODE_UNAUTHENTICATED, http=HTTPStatus.UNAUTHORIZED
    )


def page(items: list, page_number: int, size: int, total: int) -> Response:
    return ok({"items": items, "page": page_number, "size": size, "total": total})
