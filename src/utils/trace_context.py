"""为 HTTP 请求提供追踪标识 trace_id。

统一 API 响应正文中的 trace_id 与 X-Trace-ID 响应头标识同一次请求。
调用方反馈问题时可提供该值，便于检索记录了相同标识的服务端日志。
应用日志器会自动将该标识写入请求内日志；当前未实现跨服务的链路追踪。
"""

from uuid import uuid4

from flask import g, has_request_context


def get_trace_id() -> str:
    """获取当前请求的追踪标识，没有请求上下文时生成临时标识。

    请求内首次调用时生成 UUID 并存入 Flask 的 g，后续调用复用该值，
    使响应正文和响应头保持一致；不同请求分别生成标识。
    标识由服务端生成，不读取客户端传入的 X-Trace-ID。
    没有请求上下文时无法按请求复用，因此每次调用都生成新标识。
    """
    if not has_request_context():
        return uuid4().hex
    if "trace_id" not in g:
        g.trace_id = uuid4().hex
    return g.trace_id
