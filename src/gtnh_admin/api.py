"""RCON Controller：限定命令、参数校验和业务错误映射。"""

from http import HTTPStatus

from flask import current_app, request
from flask_smorest import Blueprint
from marshmallow import RAISE
from werkzeug.exceptions import MethodNotAllowed

from common.http.api_response import (
    CODE_GTNH_NOT_CONFIGURED,
    CODE_RCON_AUTHENTICATION_FAILED,
    CODE_RCON_COMMAND_REJECTED,
    CODE_RCON_CONNECTION_FAILED,
    CODE_RCON_INVALID_PLAYER,
    CODE_RCON_INVALID_RESPONSE,
    CODE_RCON_TIMEOUT,
    CODE_RCON_WRITE_UNCERTAIN,
    fail,
    ok,
)
from common.http.schemas import TRACE_ID_HEADERS, ApiResponseSchema
from gtnh_admin.schemas import (
    OnlinePlayersResponseSchema,
    PlayerNameQuerySchema,
    RconStatusResponseSchema,
    WhitelistChangeResponseSchema,
    WhitelistResponseSchema,
)
from gtnh_admin.service import rcon_service

bp = Blueprint("gtnh_admin", __name__, description="GTNH RCON 命令")
_TRACE_PARAMETERS = [
    {
        "in": "header",
        "name": "X-Trace-ID",
        "required": False,
        **TRACE_ID_HEADERS["X-Trace-ID"],
    }
]
_ERROR_RESPONSES = {
    rcon_service.RconNotConfiguredError: (
        CODE_GTNH_NOT_CONFIGURED,
        HTTPStatus.SERVICE_UNAVAILABLE,
        "尚未配置 RCON 密码",
    ),
    rcon_service.RconAuthenticationError: (
        CODE_RCON_AUTHENTICATION_FAILED,
        HTTPStatus.BAD_GATEWAY,
        "RCON 认证失败",
    ),
    rcon_service.RconConnectionError: (
        CODE_RCON_CONNECTION_FAILED,
        HTTPStatus.BAD_GATEWAY,
        "RCON 连接失败或中断",
    ),
    rcon_service.RconTimeoutError: (
        CODE_RCON_TIMEOUT,
        HTTPStatus.GATEWAY_TIMEOUT,
        "RCON 操作超时",
    ),
    rcon_service.RconResponseError: (
        CODE_RCON_INVALID_RESPONSE,
        HTTPStatus.BAD_GATEWAY,
        "无法解析 RCON 回复",
    ),
    rcon_service.RconCommandRejectedError: (
        CODE_RCON_COMMAND_REJECTED,
        HTTPStatus.BAD_GATEWAY,
        "服务端拒绝白名单修改",
    ),
    rcon_service.RconWriteUncertainError: (
        CODE_RCON_WRITE_UNCERTAIN,
        HTTPStatus.BAD_GATEWAY,
        "白名单修改结果未知，请先查询名单确认，不要直接重试",
    ),
    rcon_service.RconInvalidPlayerError: (
        CODE_RCON_INVALID_PLAYER,
        HTTPStatus.UNPROCESSABLE_ENTITY,
        "玩家名格式无效",
    ),
}


@bp.errorhandler(rcon_service.RconServiceError)
def handle_rcon_error(exc):
    code, status, message = _ERROR_RESPONSES[type(exc)]
    return fail(message, code=code, http=status)


@bp.before_request
def prevent_head_writes():
    # Flask 会为 GET 自动注册 HEAD，不能让它执行白名单写命令。
    if request.method == "HEAD" and request.endpoint in {
        "gtnh_admin.whitelist_add",
        "gtnh_admin.whitelist_remove",
    }:
        raise MethodNotAllowed(valid_methods=["GET", "OPTIONS"])


@bp.after_app_request
def disable_rcon_cache(response):
    # 包含路由匹配阶段的 405，避免 GET 写操作或查询结果被缓存。
    if request.path.startswith("/api/v1/gtnh/rcon/"):
        response.cache_control.no_store = True
    return response


def _rcon_response(schema):
    """为 RCON 端点共享响应、追踪头和业务错误文档。"""

    def decorate(view):
        view = bp.response(HTTPStatus.OK, schema, headers=TRACE_ID_HEADERS)(view)
        for status, description in (
            (HTTPStatus.SERVICE_UNAVAILABLE, "未配置 RCON（业务码 1001）"),
            (
                HTTPStatus.BAD_GATEWAY,
                "RCON 失败或写入结果未知（业务码 1002/1003/1005/1006/1007）",
            ),
            (HTTPStatus.GATEWAY_TIMEOUT, "RCON 查询或登录超时（业务码 1004）"),
            (HTTPStatus.UNPROCESSABLE_ENTITY, "参数校验失败（业务码 422 或 1008）"),
        ):
            view = bp.alt_response(
                status,
                schema=ApiResponseSchema,
                description=description,
                headers=TRACE_ID_HEADERS,
            )(view)
        return view

    return decorate


@bp.route("/gtnh/rcon/list", methods=["GET"], parameters=_TRACE_PARAMETERS)
@_rcon_response(OnlinePlayersResponseSchema)
def online_players():
    """执行 list，查询当前在线玩家。"""
    return ok(rcon_service.get_online_players(current_app.config["GTNH"]))


@bp.route("/gtnh/rcon/status", methods=["GET"], parameters=_TRACE_PARAMETERS)
@_rcon_response(RconStatusResponseSchema)
def rcon_status():
    """检查 RCON 连接和认证。

    仅检测本次连接并在结束后关闭，不执行游戏命令，不代表服务端进程状态。
    """
    return ok(rcon_service.get_rcon_status(current_app.config["GTNH"]))


@bp.route("/gtnh/rcon/whitelist", methods=["GET"], parameters=_TRACE_PARAMETERS)
@bp.route("/gtnh/rcon/whitelist/list", methods=["GET"], parameters=_TRACE_PARAMETERS)
@_rcon_response(WhitelistResponseSchema)
def whitelist_list():
    """执行 whitelist list，查询白名单成员。

    两个查询地址等价，返回名单不表示服务端已启用白名单限制。
    """
    return ok(rcon_service.get_whitelist(current_app.config["GTNH"]))


@bp.route("/gtnh/rcon/whitelist/add", methods=["GET"], parameters=_TRACE_PARAMETERS)
@bp.arguments(PlayerNameQuerySchema, location="query", unknown=RAISE)
@_rcon_response(WhitelistChangeResponseSchema)
def whitelist_add(arguments):
    """执行 whitelist add，添加白名单玩家。

    此 GET 会修改服务端状态；结果未知时先查询名单，不要直接重试。
    """
    return ok(
        rcon_service.add_whitelist_player(
            current_app.config["GTNH"], arguments["player_name"]
        )
    )


@bp.route("/gtnh/rcon/whitelist/remove", methods=["GET"], parameters=_TRACE_PARAMETERS)
@bp.arguments(PlayerNameQuerySchema, location="query", unknown=RAISE)
@_rcon_response(WhitelistChangeResponseSchema)
def whitelist_remove(arguments):
    """执行 whitelist remove，移除白名单玩家。

    此 GET 会修改服务端状态；结果未知时先查询名单，不要直接重试。
    """
    return ok(
        rcon_service.remove_whitelist_player(
            current_app.config["GTNH"], arguments["player_name"]
        )
    )
