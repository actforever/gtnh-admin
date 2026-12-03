"""通过配置的 RCON 连接查询在线玩家，不依赖 Flask。"""

import re
import struct

from mctools import RCONClient
from mctools.errors import (
    ProtocolError,
    RCONCommunicationError,
    RCONError,
)
from mctools.errors import (
    RCONAuthenticationError as ClientAuthenticationError,
)

_LIST_PATTERN = re.compile(
    r"There are (?P<online>[0-9]{1,10})(?:/| of a max of )"
    r"(?P<maximum>[0-9]{1,10}) players online:\s*(?P<players>.*)"
)
_PLAYER_PATTERN = re.compile(r"[A-Za-z0-9_]{1,16}")
_COLOR_PATTERN = re.compile(r"§[0-9a-fk-or]", re.IGNORECASE)


class RconServiceError(Exception):
    """RCON 查询业务异常。"""


class RconNotConfiguredError(RconServiceError):
    """尚未配置 RCON 凭据。"""


class RconAuthenticationError(RconServiceError):
    """服务端拒绝 RCON 登录。"""


class RconConnectionError(RconServiceError):
    """无法连接服务端或连接中断。"""


class RconTimeoutError(RconServiceError):
    """RCON 网络操作超时。"""


class RconResponseError(RconServiceError):
    """服务端回复无法解析为完整玩家列表。"""


def _parse_players(response: str) -> dict:
    """解析原版英文 list 回复；格式不符时不能冒充空列表。"""
    if not isinstance(response, str):
        raise RconResponseError("RCON 玩家列表格式无法识别")
    text = " ".join(_COLOR_PATTERN.sub("", response).split())
    match = _LIST_PATTERN.fullmatch(text)
    if match is None:
        raise RconResponseError("RCON 玩家列表格式无法识别")

    online_count = int(match["online"])
    names = match["players"].strip()
    players = [name.strip() for name in names.split(",")] if names else []
    if (
        len(players) != online_count
        or any(_PLAYER_PATTERN.fullmatch(name) is None for name in players)
        or len({name.casefold() for name in players}) != len(players)
    ):
        raise RconResponseError("RCON 玩家列表人数或名称无效")
    return {
        "online_count": online_count,
        "max_players": int(match["maximum"]),
        "players": players,
    }


def get_online_players(settings: dict) -> dict:
    """每次查询独立连接并执行固定的 list 命令，不自动重试。"""
    if not settings.get("rcon_password"):
        raise RconNotConfiguredError("尚未配置 RCON 密码")

    try:
        with RCONClient(
            settings["rcon_host"],
            port=settings["rcon_port"],
            timeout=settings["rcon_timeout"],
            format_method=RCONClient.RAW,
        ) as client:
            if not client.login(settings["rcon_password"]):
                raise RconAuthenticationError("RCON 认证失败")
            response = client.command("list")
    except TimeoutError as exc:
        raise RconTimeoutError("RCON 查询超时") from exc
    except ClientAuthenticationError as exc:
        raise RconAuthenticationError("RCON 认证失败") from exc
    except (OSError, ProtocolError, RCONCommunicationError) as exc:
        raise RconConnectionError("无法连接 GTNH 服务端或连接已中断") from exc
    except (RCONError, UnicodeError, struct.error) as exc:
        raise RconResponseError("RCON 服务端返回了无效数据") from exc

    return _parse_players(response)
