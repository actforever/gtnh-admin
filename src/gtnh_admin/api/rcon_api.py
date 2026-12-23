"""RCON Controller：限定命令、参数校验和业务错误映射。"""

import re
from http import HTTPStatus

from flask import current_app, request
from flask_smorest import Blueprint
from marshmallow import RAISE

from common.http.api_response import (
    CODE_RCON_AUTHENTICATION_FAILED,
    CODE_RCON_COMMAND_REJECTED,
    CODE_RCON_CONNECTION_FAILED,
    CODE_RCON_INVALID_PLAYER,
    CODE_RCON_INVALID_RESPONSE,
    CODE_RCON_NOT_CONFIGURED,
    CODE_RCON_TIMEOUT,
    CODE_RCON_WRITE_UNCERTAIN,
    fail,
    ok,
)
from common.http.schemas import TRACE_ID_HEADERS, TRACE_PARAMETERS, ApiResponseSchema
from gtnh_admin.api.control_api import handle_control_error
from gtnh_admin.schemas import (
    OnlinePlayersResponseSchema,
    PlayerNameQuerySchema,
    RconInfoResponseSchema,
    WhitelistChangeResponseSchema,
    WhitelistResponseSchema,
)
from gtnh_admin.service import rcon_service
from gtnh_admin.service.control_service import ControlConflict

bp = Blueprint("gtnh_rcon", __name__, description="GTNH RCON 命令")
bp.register_error_handler(ControlConflict, handle_control_error)
_ERROR_RESPONSES = {
    rcon_service.RconNotConfiguredError: (
        CODE_RCON_NOT_CONFIGURED,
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
        "无法建立 RCON 连接",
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
        None,
    ),
    rcon_service.RconWriteUncertainError: (
        CODE_RCON_WRITE_UNCERTAIN,
        HTTPStatus.BAD_GATEWAY,
        None,
    ),
    rcon_service.RconInvalidPlayerError: (
        CODE_RCON_INVALID_PLAYER,
        HTTPStatus.UNPROCESSABLE_ENTITY,
        "玩家名格式无效",
    ),
}


@bp.errorhandler(rcon_service.RconServiceError)
def handle_rcon_error(ex):
    code, status, message = _ERROR_RESPONSES[type(ex)]
    return fail(message or str(ex), code=code, http=status)


@bp.errorhandler(HTTPStatus.UNPROCESSABLE_ENTITY)
def handle_whitelist_query_error(ex):
    errors = getattr(ex, "data", {}).get("messages", {})
    if "query" not in errors:
        return fail("请求参数无效", code=ex.code, http=ex.code)
    name = request.args.get("player_name", "")
    if "player_name" not in errors["query"]:
        message = "白名单操作只接受 player_name 参数"
    elif not name:
        message = "请提供玩家名"
    elif re.fullmatch(r"\w{1,16}", name):
        verb = "移出" if request.endpoint == f"{bp.name}.whitelist_remove" else "加入"
        message = f"无法将 {name} {verb}白名单"
    else:
        message = "玩家名须为 1 至 16 位英文字母、数字或下划线"
    return fail(message, code=ex.code, http=ex.code, data={"errors": errors})


@bp.after_app_request
def disable_rcon_cache(response):
    # 包含路由匹配阶段的 405，统一禁用接口缓存。
    if request.path.startswith("/api/v1/gtnh/rcon/"):
        response.cache_control.no_store = True
    return response


def _rcon_response(schema, http=HTTPStatus.OK):
    """为 RCON 端点共享响应、追踪头和业务错误文档。"""

    def decorate(view):
        view = bp.response(http, schema, headers=TRACE_ID_HEADERS)(view)
        if schema is WhitelistChangeResponseSchema:
            view = bp.alt_response(
                HTTPStatus.CONFLICT,
                schema=ApiResponseSchema,
                description="服务正在维护，未修改白名单",
                headers=TRACE_ID_HEADERS,
            )(view)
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


@bp.route("/rcon/list", methods=["GET"], parameters=TRACE_PARAMETERS)
@_rcon_response(OnlinePlayersResponseSchema)
def online_players():
    """执行 list，查询当前在线玩家。"""
    return ok(rcon_service.get_online_players(current_app.config["GTNH"]["rcon"]))


@bp.route("/rcon/info", methods=["GET"], parameters=TRACE_PARAMETERS)
@_rcon_response(RconInfoResponseSchema)
def rcon_info():
    """检查 RCON 连接和认证。

    仅检测本次连接并在结束后关闭，不执行游戏命令，不代表服务端进程状态。
    """
    return ok(rcon_service.get_rcon_info(current_app.config["GTNH"]["rcon"]))


@bp.route("/rcon/whitelist", methods=["GET"], parameters=TRACE_PARAMETERS)
@bp.route("/rcon/whitelist/list", methods=["GET"], parameters=TRACE_PARAMETERS)
@_rcon_response(WhitelistResponseSchema)
def whitelist_list():
    """执行 whitelist list，查询白名单成员。

    两个查询地址等价，返回名单不表示服务端已启用白名单限制。
    """
    return ok(rcon_service.get_whitelist(current_app.config["GTNH"]["rcon"]))


@bp.route("/rcon/whitelist/add", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(PlayerNameQuerySchema, location="query", unknown=RAISE)
@_rcon_response(WhitelistChangeResponseSchema)
def whitelist_add(arguments):
    """先查询白名单，玩家已在名单中时跳过添加。changed 表示本次是否确认添加。"""
    with current_app.extensions["gtnh_control"].maintenance_window(shared=True):
        data = rcon_service.add_whitelist_player(
            current_app.config["GTNH"]["rcon"], arguments["player_name"]
        )
    name = data["player_name"]
    return ok(
        data,
        message=f"已将 {name} 加入白名单"
        if data["changed"]
        else f"{name} 已在白名单中，无需重复添加",
    )


@bp.route("/rcon/whitelist/remove", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(PlayerNameQuerySchema, location="query", unknown=RAISE)
@_rcon_response(WhitelistChangeResponseSchema)
def whitelist_remove(arguments):
    """先查询白名单，玩家不在名单中时跳过移除。changed 表示本次是否确认移除。"""
    with current_app.extensions["gtnh_control"].maintenance_window(shared=True):
        data = rcon_service.remove_whitelist_player(
            current_app.config["GTNH"]["rcon"], arguments["player_name"]
        )
    name = data["player_name"]
    return ok(
        data,
        message=f"已将 {name} 移出白名单"
        if data["changed"]
        else f"{name} 不在白名单中，无需移除",
    )
