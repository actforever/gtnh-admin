"""通过 X-Trace-ID 请求头和响应头关联请求及日志，正文不携带追踪字段。

复用格式有效的上游 ID，缺失或无效时生成新 UUID。未来调用下游服务时，
应将 get_trace_id() 的结果放入出站请求头 X-Trace-ID，沿用同一追踪标识。
该标识仅供日志关联，不用于鉴权、权限判断或业务幂等。
"""

import re
from uuid import uuid4

from flask import has_request_context, request

_TRACE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_TRACE_ID_KEY = "redstinger.trace_id"


def get_trace_id() -> str:
    """获取当前请求的追踪标识，没有请求上下文时生成临时 UUID。

    接收入站 X-Trace-ID：长度 1 至 128，首字符为 ASCII 字母或数字，
    后续仅允许 ASCII 字母、数字、点、下划线和连字符；其他值全部忽略。
    使用请求自身的 environ 缓存，使日志、出站请求和响应头使用同一值。
    即使多个请求复用应用上下文，也不会串用缓存。

    没有请求上下文时每次调用生成新标识；后台任务需要显式保存和传递。
    """
    if not has_request_context():
        return uuid4().hex
    if _TRACE_ID_KEY not in request.environ:
        incoming = request.headers.get("X-Trace-ID", "")
        request.environ[_TRACE_ID_KEY] = (
            incoming if _TRACE_ID_PATTERN.fullmatch(incoming) else uuid4().hex
        )
    return request.environ[_TRACE_ID_KEY]
