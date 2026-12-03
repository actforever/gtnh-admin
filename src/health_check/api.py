"""健康检查 Controller。"""

from flask_smorest import Blueprint

from common.http.api_response import ok
from common.http.schemas import TRACE_ID_HEADERS
from health_check import service
from health_check.schemas import HealthCheckResponseSchema

bp = Blueprint("health_check", __name__, description="HTTP 服务健康检查")


@bp.route("/health", methods=["GET"])
@bp.doc(
    parameters=[
        {
            "in": "header",
            "name": "X-Trace-ID",
            "required": False,
            **TRACE_ID_HEADERS["X-Trace-ID"],
        }
    ]
)
@bp.response(
    200,
    HealthCheckResponseSchema,
    description="HTTP 服务正常运行",
    headers=TRACE_ID_HEADERS,
)
def health_check():
    """检查 HTTP 服务是否存活。"""
    # 当前服务不依赖外部资源，没有需要映射的业务异常。
    return ok(service.get_status())
