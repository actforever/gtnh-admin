"""每个请求复用一个由服务端生成的 trace ID。"""

from uuid import uuid4

from flask import g, has_request_context


def get_trace_id() -> str:
    if not has_request_context():
        return uuid4().hex
    if "trace_id" not in g:
        g.trace_id = uuid4().hex
    return g.trace_id
