"""内核收到的已校验输入，来源可以是 API、日志或定时器。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Signal:
    kind: str
    args: tuple = ()
