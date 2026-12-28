"""HTTP 控制器只提交由固定路由和校验参数构造的信号。"""

from flask import current_app

from core.signal import Signal


def dispatch(kind, *args):
    return current_app.extensions["core"].dispatch(Signal(kind, args))
