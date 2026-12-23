"""GTNH Controller：服务生命周期接口。"""

from http import HTTPStatus

from flask import current_app, request
from flask_smorest import Blueprint
from marshmallow import RAISE

from common.http import api_response as response
from common.http.schemas import TRACE_ID_HEADERS, TRACE_PARAMETERS, ApiResponseSchema
from gtnh_admin.schemas import (
    ControlCleanupResponseSchema,
    ControlInfoResponseSchema,
    ControlLogsQuerySchema,
    ControlLogsResponseSchema,
    ControlOperationResponseSchema,
    ControlResponseSchema,
)
from gtnh_admin.service import control_service as service

bp = Blueprint("gtnh_server", __name__, description="GTNH 服务生命周期")

_ERRORS = {
    service.EngineUnavailable: (
        response.CODE_CONTROL_ENGINE_UNAVAILABLE,
        HTTPStatus.BAD_GATEWAY,
    ),
    service.TargetNotFound: (
        response.CODE_CONTROL_TARGET_NOT_FOUND,
        HTTPStatus.NOT_FOUND,
    ),
    service.ControlConflict: (response.CODE_CONTROL_CONFLICT, HTTPStatus.CONFLICT),
    service.ControlTimeout: (response.CODE_CONTROL_TIMEOUT, HTTPStatus.GATEWAY_TIMEOUT),
    service.ControlUncertain: (response.CODE_CONTROL_UNCERTAIN, HTTPStatus.BAD_GATEWAY),
}


@bp.errorhandler(service.ControlError)
def handle_control_error(ex):
    code, status = _ERRORS[type(ex)]
    return response.fail(str(ex) or type(ex).__doc__, code=code, http=status)


@bp.before_request
def reject_parameters():
    if request.endpoint == f"{bp.name}.logs":
        if request.stream.read(1) or any(len(v) > 1 for _, v in request.args.lists()):
            return response.fail("不接受请求体或重复参数")
        return None
    if request.args or request.stream.read(1):
        return response.fail("接口不接受参数或请求体")


@bp.after_app_request
def disable_cache(result):
    if request.path.startswith("/api/v1/gtnh/server/"):
        result.cache_control.no_store = True
    return result


def _control_response(schema, http=HTTPStatus.OK, *, allow_noop=False):
    def decorate(view):
        view = bp.response(http, schema, headers=TRACE_ID_HEADERS)(view)
        if allow_noop:
            view = bp.alt_response(
                HTTPStatus.OK,
                schema=schema,
                description="服务已处于目标状态，无需创建任务",
                headers=TRACE_ID_HEADERS,
            )(view)
        for status in (400, 404, 409, 502, 504):
            view = bp.alt_response(
                status, schema=ApiResponseSchema, headers=TRACE_ID_HEADERS
            )(view)
        return view

    return decorate


def _control():
    return current_app.extensions["gtnh_control"]


@bp.route("/gtnh/server/status", methods=["GET"], parameters=TRACE_PARAMETERS)
@_control_response(ControlResponseSchema)
def status():
    """查询服务状态"""
    result = _control().status()
    return response.ok(result, message=result.pop("message"))


@bp.route("/gtnh/server/info", methods=["GET"], parameters=TRACE_PARAMETERS)
@_control_response(ControlInfoResponseSchema)
def info():
    """检查服务控制器健康状态"""
    result = _control().info()
    return response.ok(result, message=result.pop("message"))


@bp.route("/gtnh/server/logs", methods=["GET"], parameters=TRACE_PARAMETERS)
@bp.arguments(ControlLogsQuerySchema, location="query", unknown=RAISE)
@_control_response(ControlLogsResponseSchema)
def logs(arguments):
    """查询最近的服务日志，从末尾跳过 skip 行后按原顺序返回。"""
    lines = _control().logs(**arguments)
    message = (
        "查询成功" if lines else "超出查询范围" if arguments["skip"] else "暂无服务日志"
    )
    return response.ok({"lines": lines}, message=message)


def _operation_response(result):
    http = HTTPStatus.ACCEPTED if result["in_progress"] else HTTPStatus.OK
    return response.ok(result, message=result.pop("message")), http


@bp.route("/gtnh/server/validate", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response(ApiResponseSchema)
def validate():
    """检查并按需准备服务资源"""
    _control().validate()
    return response.ok(message="服务资源已准备")


@bp.route("/gtnh/server/start", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response(ControlOperationResponseSchema, HTTPStatus.ACCEPTED, allow_noop=True)
def start():
    """启动服务"""
    return _operation_response(_control().start())


@bp.route("/gtnh/server/stop", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response(ControlOperationResponseSchema, HTTPStatus.ACCEPTED, allow_noop=True)
def stop():
    """停止服务"""
    return _operation_response(_control().stop())


@bp.route("/gtnh/server/restart", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response(ControlOperationResponseSchema, HTTPStatus.ACCEPTED)
def restart():
    """重启服务"""
    return _operation_response(_control().restart())


@bp.route("/gtnh/server/cleanup", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response(ControlCleanupResponseSchema)
def cleanup():
    """清理已停止服务的资源

    同步清理，未挂载的服务数据和本地日志可能丢失，挂载目录保留。
    资源不存在时返回 removed=false。服务未停止或处于维护中时返回 409。
    """
    result = _control().cleanup()
    return response.ok(result, message=result.pop("message"))
