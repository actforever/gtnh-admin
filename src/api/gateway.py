"""只转交匹配的 GTNH 路由，目标固定在部署配置中。"""

from http import HTTPStatus
from http.client import HTTPConnection, HTTPException

from flask import Response, request

from common.http.api_response import CODE_CONTROL_ENGINE_UNAVAILABLE, fail
from utils.trace_context import get_trace_id


def forward(host):
    connection = HTTPConnection(host, 8000, timeout=25)
    headers = {"X-Trace-ID": get_trace_id()}
    if request.content_type:
        headers["Content-Type"] = request.content_type
    try:
        connection.request(
            request.method, request.full_path, body=request.get_data(), headers=headers
        )
        reply = connection.getresponse()
        return Response(reply.read(), reply.status, content_type="application/json")
    except (HTTPException, OSError):
        return fail(
            "内核连接失败，操作结果未确认",
            code=CODE_CONTROL_ENGINE_UNAVAILABLE,
            http=HTTPStatus.BAD_GATEWAY,
        )
    finally:
        connection.close()
