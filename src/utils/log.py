"""应用日志实例与启动配置。

业务模块使用 from utils.log import log，然后调用 log.info / log.exception。
应用工厂在启动时调用 configure_logging；导入本模块不会创建目录或文件。
"""

import logging
import os
from pathlib import Path

from concurrent_log_handler import ConcurrentTimedRotatingFileHandler

from utils.logger import TraceFormatter

__all__ = ["configure_logging", "log"]

log = logging.getLogger("redstinger")
_handlers: list[logging.Handler] = []


def configure_logging() -> None:
    """按环境变量初始化日志；仅在启动时调用，不用于请求中的热重配置。

    LOG_LEVEL 默认为 INFO。默认输出到控制台 stderr；LOG_DIR 非空时，
    同时写 default.log 和 ERROR 以上级别的 error.log。文件按 UTC 午夜
    轮转，保留 14 个归档。每个服务进程独立初始化，使用相同轮转参数。

    重复调用会替换并关闭本模块创建的 handler，不累加输出，也不改动
    root 或第三方 logger。无效配置或无法创建日志文件会直接抛出异常。
    """
    level_name = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
    if level_name not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError("LOG_LEVEL 必须为 DEBUG、INFO、WARNING、ERROR 或 CRITICAL")
    level = logging.getLevelNamesMapping()[level_name]
    directory = os.environ.get("LOG_DIR", "").strip()
    formatter = TraceFormatter()
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    try:
        if directory:
            log_dir = Path(directory).expanduser().resolve()
            log_dir.mkdir(parents=True, exist_ok=True)
            for filename, minimum_level in [
                ("default.log", level),
                ("error.log", max(level, logging.ERROR)),
            ]:
                # 轮转库延迟打开日志文件，启动时先验证目标可写。
                with (log_dir / filename).open("a", encoding="utf-8"):
                    pass
                handler = ConcurrentTimedRotatingFileHandler(
                    str(log_dir / filename),
                    when="midnight",
                    interval=1,
                    backupCount=14,
                    encoding="utf-8",
                    utc=True,
                )
                handler.setLevel(minimum_level)
                handlers.append(handler)
        handlers[0].setLevel(level)
        for handler in handlers:
            handler.setFormatter(formatter)
    except Exception:
        for handler in handlers:
            handler.close()
        raise

    for handler in _handlers:
        log.removeHandler(handler)
        handler.close()
    for handler in handlers:
        log.addHandler(handler)
    _handlers[:] = handlers
    log.setLevel(level)
    log.propagate = False
