"""GTNH 服务生命周期接口，目标与驱动均由后端配置。"""

from http import HTTPStatus

from flask import current_app, request
from flask_smorest import Blueprint

from common.http import api_response as response
from common.http.schemas import TRACE_ID_HEADERS, TRACE_PARAMETERS, ApiResponseSchema
from gtnh_admin.schemas import ControlResponseSchema
from gtnh_admin.service import control_service as service

bp = Blueprint("gtnh_control", __name__, description="GTNH 服务生命周期")

_ERRORS = {
    service.EngineUnavailable: (
        response.CODE_CONTROL_ENGINE_UNAVAILABLE,
        HTTPStatus.BAD_GATEWAY,
        "无法访问 Docker Engine 或获取有效状态",
    ),
    service.TargetNotFound: (
        response.CODE_CONTROL_TARGET_NOT_FOUND,
        HTTPStatus.NOT_FOUND,
        "未找到配置的 GTNH 容器",
    ),
    service.ControlConflict: (
        response.CODE_CONTROL_CONFLICT,
        HTTPStatus.CONFLICT,
        "已有启停操作、容器状态冲突或无法安全停止，请检查容器状态与日志",
    ),
    service.ControlTimeout: (
        response.CODE_CONTROL_TIMEOUT,
        HTTPStatus.GATEWAY_TIMEOUT,
        "查询 Docker Engine 超时",
    ),
    service.ControlUncertain: (
        response.CODE_CONTROL_UNCERTAIN,
        HTTPStatus.BAD_GATEWAY,
        "操作结果未确认，请查询服务状态和日志，不要直接重试",
    ),
}


@bp.errorhandler(service.ControlError)
def handle_control_error(exc):
    code, status, message = _ERRORS[type(exc)]
    return response.fail(message, code=code, http=status)


@bp.before_request
def reject_parameters():
    if request.args or request.stream.read(1):
        return response.fail("生命周期接口不接受查询参数或请求体")


@bp.after_request
def disable_cache(result):
    result.cache_control.no_store = True
    return result


def _control_response(view):
    view = bp.response(200, ControlResponseSchema, headers=TRACE_ID_HEADERS)(view)
    for status, description in (
        (400, "不接受请求参数"),
        (404, "目标不存在（1102）"),
        (409, "启停冲突或停止异常（1103）"),
        (502, "引擎不可用（1101）或操作结果未确认（1105）"),
        (504, "查询超时（1104）"),
    ):
        view = bp.alt_response(
            status,
            schema=ApiResponseSchema,
            headers=TRACE_ID_HEADERS,
            description=description,
        )(view)
    return view


def _session(*, write: bool):
    return service.control_session(current_app.config["GTNH"]["control"], write=write)


@bp.route("/gtnh/status", methods=["GET"], parameters=TRACE_PARAMETERS)
@_control_response
def status():
    """查询 GTNH 容器状态。游戏是否就绪需另查 RCON。"""
    with _session(write=False) as control:
        return response.ok(control.status())


@bp.route("/gtnh/start", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response
def start():
    """启动已有容器。已运行时直接返回当前状态。"""
    with _session(write=True) as control:
        return response.ok(control.start())


@bp.route("/gtnh/stop", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response
def stop():
    """请求停止并确认退出。停止等待超时不会触发强杀。"""
    with _session(write=True) as control:
        return response.ok(control.stop())


@bp.route("/gtnh/restart", methods=["POST"], parameters=TRACE_PARAMETERS)
@_control_response
def restart():
    """停止后再启动同一容器。任何一步失败都不自动重试。"""
    with _session(write=True) as control:
        return response.ok(control.restart())
