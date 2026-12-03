"""GTNH 管理 Controller：调用 Service 并映射业务错误。"""

from http import HTTPStatus

from flask import current_app
from flask_smorest import Blueprint

from common.http.api_response import (
    CODE_GTNH_NOT_CONFIGURED,
    CODE_RCON_AUTHENTICATION_FAILED,
    CODE_RCON_CONNECTION_FAILED,
    CODE_RCON_INVALID_RESPONSE,
    CODE_RCON_TIMEOUT,
    fail,
    ok,
)
from common.http.schemas import TRACE_ID_HEADERS, ApiResponseSchema
from gtnh_admin.schemas import OnlinePlayersResponseSchema
from gtnh_admin.service import rcon_service

bp = Blueprint("gtnh_admin", __name__, description="GTNH 服务端管理")


@bp.route("/gtnh/players", methods=["GET"])
@bp.doc(
    parameters=[
        {
            "in": "header",
            "name": "X-Trace-ID",
            "required": False,
            **TRACE_ID_HEADERS["X-Trace-ID"],
        }
    ],
)
@bp.response(
    HTTPStatus.OK,
    OnlinePlayersResponseSchema,
    description="查询 GTNH 当前在线玩家",
    headers=TRACE_ID_HEADERS,
)
@bp.alt_response(
    HTTPStatus.SERVICE_UNAVAILABLE,
    schema=ApiResponseSchema,
    description="RCON 凭据尚未配置（业务码 1001）",
    headers=TRACE_ID_HEADERS,
)
@bp.alt_response(
    HTTPStatus.BAD_GATEWAY,
    schema=ApiResponseSchema,
    description="RCON 认证失败、连接失败或回复无效（业务码 1002、1003、1005）",
    headers=TRACE_ID_HEADERS,
)
@bp.alt_response(
    HTTPStatus.GATEWAY_TIMEOUT,
    schema=ApiResponseSchema,
    description="RCON 查询超时（业务码 1004）",
    headers=TRACE_ID_HEADERS,
)
def online_players():
    """查询 GTNH 当前在线玩家。

    返回在线人数、服务端人数上限和玩家名列表。
    """
    try:
        data = rcon_service.get_online_players(current_app.config["GTNH"])
    except rcon_service.RconNotConfiguredError:
        return fail(
            "尚未配置 RCON 密码",
            code=CODE_GTNH_NOT_CONFIGURED,
            http=HTTPStatus.SERVICE_UNAVAILABLE,
        )
    except rcon_service.RconAuthenticationError:
        return fail(
            "RCON 认证失败",
            code=CODE_RCON_AUTHENTICATION_FAILED,
            http=HTTPStatus.BAD_GATEWAY,
        )
    except rcon_service.RconConnectionError:
        return fail(
            "无法连接 GTNH 服务端或连接已中断",
            code=CODE_RCON_CONNECTION_FAILED,
            http=HTTPStatus.BAD_GATEWAY,
        )
    except rcon_service.RconTimeoutError:
        return fail(
            "RCON 查询超时",
            code=CODE_RCON_TIMEOUT,
            http=HTTPStatus.GATEWAY_TIMEOUT,
        )
    except rcon_service.RconResponseError:
        return fail(
            "无法解析 GTNH 在线玩家列表",
            code=CODE_RCON_INVALID_RESPONSE,
            http=HTTPStatus.BAD_GATEWAY,
        )
    return ok(data)
