"""健康检查业务逻辑；未来业务异常在本层定义并抛出。"""


def get_status() -> dict[str, str]:
    return {"status": "ok"}
