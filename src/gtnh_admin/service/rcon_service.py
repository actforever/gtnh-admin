"""执行限定的 RCON 命令并解析结果，不依赖 Flask。"""

import re
import struct
from contextlib import contextmanager
from time import perf_counter

from gevent import Timeout
from mctools import RCONClient
from mctools.errors import ProtocolError, RCONCommunicationError, RCONError
from mctools.errors import RCONAuthenticationError as ClientAuthenticationError

_LIST_PATTERN = re.compile(
    r"There are (?P<online>[0-9]{1,10})(?:/| of a max of )"
    r"(?P<maximum>[0-9]{1,10}) players online:\s*(?P<players>.*)"
)
_WHITELIST_PATTERN = re.compile(
    r"There are (?P<count>[0-9]{1,10})"
    r"(?: \(out of [0-9]{1,10} seen\))? whitelisted players:\s*(?P<players>.*)"
)
_PLAYER_PATTERN = re.compile(r"[A-Za-z0-9_]{1,16}")
_COLOR_PATTERN = re.compile(r"§[0-9a-fk-or]", re.IGNORECASE)


class RconServiceError(Exception):
    """RCON 业务异常。"""


class RconNotConfiguredError(RconServiceError):
    """尚未配置 RCON 凭据。"""


class RconAuthenticationError(RconServiceError):
    """服务端拒绝 RCON 登录。"""


class RconConnectionError(RconServiceError):
    """无法连接服务端或连接中断。"""


class RconTimeoutError(RconServiceError):
    """RCON 网络操作超时。"""


class RconResponseError(RconServiceError):
    """服务端回复格式无效。"""


class RconCommandRejectedError(RconServiceError):
    """服务端明确拒绝写命令。"""


class RconWriteUncertainError(RconServiceError):
    """写命令已尝试发送，但不能确定服务端是否完成修改。"""


class RconInvalidPlayerError(RconServiceError):
    """玩家名不符合命令参数约束。"""


@contextmanager
def _connection(settings: dict):
    if not settings.get("password"):
        raise RconNotConfiguredError("尚未配置 RCON 密码")
    try:
        # gevent 计时覆盖整次操作，避免多次 socket 等待累计超过配置上限。
        with (
            Timeout(settings["timeout"], RconTimeoutError("RCON 操作超时")),
            RCONClient(
                settings["host"],
                port=settings["port"],
                timeout=settings["timeout"],
                format_method=RCONClient.RAW,
            ) as client,
        ):
            if not client.login(settings["password"]):
                raise RconAuthenticationError("RCON 认证失败")
            yield client
    except TimeoutError as ex:
        raise RconTimeoutError("RCON 操作超时") from ex
    except ClientAuthenticationError as ex:
        raise RconAuthenticationError("RCON 认证失败") from ex
    except (OSError, ProtocolError, RCONCommunicationError) as ex:
        raise RconConnectionError("无法连接 Minecraft 服务端或连接已中断") from ex
    except (RCONError, UnicodeError, struct.error) as ex:
        raise RconResponseError("RCON 服务端返回了无效数据") from ex


def _normalized_text(response: str) -> str:
    if not isinstance(response, str):
        raise RconResponseError("RCON 回复不是文本")
    return " ".join(_COLOR_PATTERN.sub("", response).split())


def _parse_names(text: str, count: int) -> list[str]:
    # 1.7.10 的 whitelist list 使用 joinNiceString，末尾分隔符为 and。
    players = re.split(r",\s*|\s+and\s+", text.strip()) if text.strip() else []
    players = [name.strip() for name in players]
    if (
        len(players) != count
        or any(_PLAYER_PATTERN.fullmatch(name) is None for name in players)
        or len({name.casefold() for name in players}) != len(players)
    ):
        raise RconResponseError("RCON 名单人数或名称无效")
    return players


def _parse_players(response: str) -> dict:
    match = _LIST_PATTERN.fullmatch(_normalized_text(response))
    if match is None:
        raise RconResponseError("RCON 玩家列表格式无法识别")
    online_count = int(match["online"])
    return {
        "online_count": online_count,
        "max_players": int(match["maximum"]),
        "players": _parse_names(match["players"], online_count),
    }


def get_online_players(settings: dict) -> dict:
    """每次查询独立连接并执行固定的 list 命令，不自动重试。"""
    with _connection(settings) as client:
        response = client.command("list")
    return _parse_players(response)


def get_rcon_info(settings: dict) -> dict:
    """检测本次连接和认证，结束后关闭连接，不判断服务端进程状态。"""
    start = perf_counter()
    with _connection(settings):
        pass
    return {
        "healthy": True,
        "elapsed_ms": round((perf_counter() - start) * 1000, 3),
    }


def get_whitelist(settings: dict) -> dict:
    """查询白名单成员；名单本身不表明白名单开关是否开启。"""
    with _connection(settings) as client:
        return _read_whitelist(client)


def _read_whitelist(client: RCONClient) -> dict:
    text = _normalized_text(client.command("whitelist list"))
    if text.removesuffix(".") in _REJECTIONS:
        raise RconCommandRejectedError("服务端拒绝白名单查询")
    if text.rstrip(".") == "There are no whitelisted players":
        return {"count": 0, "players": []}
    match = _WHITELIST_PATTERN.fullmatch(text)
    if match is None:
        raise RconResponseError("RCON 白名单格式无法识别")
    count = int(match["count"])
    return {"count": count, "players": _parse_names(match["players"], count)}


def _write(
    settings: dict,
    command: str,
    uncertain: str,
    *,
    whitelist_target: tuple[str, bool] | None = None,
) -> tuple[str, str] | None:
    command_started = False
    try:
        with _connection(settings) as client:
            if whitelist_target is not None:
                name, desired = whitelist_target
                players = _read_whitelist(client)["players"]
                present = any(
                    player.casefold() == name.casefold() for player in players
                )
                if present == desired:
                    return None
            command_started = True
            response = client.command(command)
        return response, _normalized_text(response)
    except RconServiceError as ex:
        if command_started:
            raise RconWriteUncertainError(uncertain) from ex
        raise


_REJECTIONS = {
    "You do not have permission to use this command",
    "Unknown command. Try /help for a list of commands",
}


def create_snapshot(settings: dict, name: str | None = None) -> dict:
    """只确认模组接受了命令，文件完成情况由快照列表反映。"""
    uncertain = "快照结果未知，请先查询快照列表，不要直接重试"
    command = "backup start"
    if name is not None:
        if not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}){5}-[0-9a-f]{32}", name):
            raise RconCommandRejectedError("快照内部名称无效")
        command += " " + name
    _, text = _write(settings, command, uncertain)
    if text == "Rcon launched a manual backup!":
        return {"accepted": True}
    if text == "Backup in progress!":
        return {"accepted": False}
    if text.removesuffix(".") in _REJECTIONS:
        raise RconCommandRejectedError("服务端拒绝快照命令")
    raise RconWriteUncertainError(uncertain)


def _change_whitelist(settings: dict, player_name: str, *, add: bool) -> dict:
    if (
        not isinstance(player_name, str)
        or _PLAYER_PATTERN.fullmatch(player_name) is None
    ):
        raise RconInvalidPlayerError("玩家名须为 1 至 16 位英文字母、数字或下划线")
    action = "add" if add else "remove"
    uncertain = "白名单修改结果未知，请先查询名单确认，不要直接重试"
    result = _write(
        settings,
        f"whitelist {action} {player_name}",
        uncertain,
        whitelist_target=(player_name, add),
    )
    if result is None:
        return {
            "player_name": player_name,
            "whitelisted": add,
            "changed": False,
            "response": "",
        }
    response, text = result
    text = text.removesuffix(".")

    verb, preposition = ("Added", "to") if add else ("Removed", "from")
    success = re.fullmatch(
        rf"{verb} (?P<name>[A-Za-z0-9_]{{1,16}}) {preposition} the whitelist", text
    )
    if success and success["name"].casefold() == player_name.casefold():
        return {
            "player_name": success["name"],
            "whitelisted": add,
            "changed": True,
            "response": response,
        }

    rejected = re.fullmatch(
        rf"Could not {action} (?P<name>[A-Za-z0-9_]{{1,16}})"
        rf" {preposition} the whitelist",
        text,
    )
    rejected_target = rejected is not None and (
        rejected["name"].casefold() == player_name.casefold()
    )
    if add and rejected_target:
        raise RconCommandRejectedError(f"无法将 {player_name} 加入白名单")
    # 预查后其他调用者仍可能先一步完成修改。
    if (add and text == "Player is already whitelisted") or (
        not add and (rejected_target or text == "Player is not whitelisted")
    ):
        return {
            "player_name": player_name,
            "whitelisted": add,
            "changed": False,
            "response": response,
        }
    if text in _REJECTIONS or text in {
        "Player is already whitelisted",
        "Player is not whitelisted",
    }:
        raise RconCommandRejectedError("服务端拒绝白名单修改")
    raise RconWriteUncertainError(uncertain)


def add_whitelist_player(settings: dict, player_name: str) -> dict:
    """仅在成员不存在时添加，不自动重试。"""
    return _change_whitelist(settings, player_name, add=True)


def remove_whitelist_player(settings: dict, player_name: str) -> dict:
    """仅在成员存在时移除，不自动重试。"""
    return _change_whitelist(settings, player_name, add=False)
