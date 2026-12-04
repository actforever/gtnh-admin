"""GTNH Controller：固定目标的容器生命周期接口。"""

from http import HTTPStatus

from flask import current_app, request
from flask_smorest import Blueprint

from common.http import api_response as response
from common.http.schemas import TRACE_ID_HEADERS, TRACE_PARAMETERS, ApiResponseSchema
from gtnh_admin import service
from gtnh_admin.schemas import (
    ControlInfoResponseSchema,
    ControlOperationResponseSchema,
    ControlResponseSchema,
)

bp = Blueprint("gtnh_control", __name__, description="GTNH 服务生命周期")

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
def handle_control_error(exc):
    code, status = _ERRORS[type(exc)]
    return response.fail(type(exc).__doc__, code=code, http=status)


@bp.before_request
def reject_parameters():
    if request.args or request.stream.read(1):
        return response.fail("生命周期接口不接受查询参数或请求体")


@bp.after_app_request
def disable_cache(result):
    if request.path.startswith("/api/v1/gtnh/control/"):
        result.cache_control.no_store = True
    return result


def _control_response(schema, http=HTTPStatus.OK):
    def decorate(view):
        view = bp.response(http, schema, headers=TRACE_ID_HEADERS)(view)
        for status in (400, 404, 409, 502, 504):
            view = bp.alt_response(
                status, schema=ApiResponseSchema, headers=TRACE_ID_HEADERS
            )(view)
        return view

    return decorate


def _control():
    return current_app.extensions["gtnh_control"]


@bp.route("/gtnh/control/status", methods=["GET"], parameters=TRACE_PARAMETERS)
@_control_response(ControlResponseSchema)
def status():
    """同步查询容器状态与最近任务快照，不等待启停任务。"""
    return response.ok(_control().status())


@bp.route("/gtnh/control/info", methods=["GET"], parameters=TRACE_PARAMETERS)
@_control_response(ControlInfoResponseSchema)
def info():
    """检查控制器健康状态，返回精简 Engine 信息。"""
    return response.ok(_control().info())


def _submit(action):
    result = getattr(_control(), action)()
    return response.ok(result, message=result["message"]), HTTPStatus.ACCEPTED


@bp.route("/gtnh/control/start", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response(ControlOperationResponseSchema, HTTPStatus.ACCEPTED)
def start():
    """提交创建并运行容器的任务；已有操作时返回当前任务。"""
    return _submit("start")


@bp.route("/gtnh/control/stop", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response(ControlOperationResponseSchema, HTTPStatus.ACCEPTED)
def stop():
    """提交停止并移除容器的任务，保留挂载目录与卷。"""
    return _submit("stop")


@bp.route("/gtnh/control/restart", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response(ControlOperationResponseSchema, HTTPStatus.ACCEPTED)
def restart():
    """提交停止、移除后重新创建运行的任务；任一步失败即中止。"""
    return _submit("restart")
