"""日志格式化工具，供控制台和文件 handler 共用。"""

import copy
import json
import logging
import time

from flask import has_request_context

from utils.trace_context import get_trace_id


class TraceFormatter(logging.Formatter):
    """输出 UTC 时间、级别、请求标识和调用位置，保留原生异常堆栈。

    请求内的 trace_id 与 X-Trace-ID 响应头一致；请求外使用 "-"，避免为每条
    后台日志生成没有请求关联意义的 UUID。字典消息以中文 JSON 输出。
    """

    converter = time.gmtime

    def __init__(self) -> None:
        super().__init__(
            fmt=(
                "[%(asctime)s]|%(levelname)s|trace_id:%(trace_id)s|"
                "%(pathname)s|line:%(lineno)d|%(funcName)s|%(message)s"
            ),
            datefmt="%Y-%m-%dT%H:%M:%SZ",
        )

    def format(self, record: logging.LogRecord) -> str:
        # 同一记录会交给多个 handler，格式化时不改动它们共享的原始消息。
        record = copy.copy(record)
        record.trace_id = get_trace_id() if has_request_context() else "-"
        if isinstance(record.msg, dict) and not record.args:
            record.msg = json.dumps(record.msg, ensure_ascii=False, default=str)
        return super().format(record)
