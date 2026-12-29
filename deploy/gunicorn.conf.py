"""Gunicorn 与 Flask 本地入口使用同一套应用配置。"""

from utils.config import docs_address, load_config


def _bind_address(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


settings = load_config()["app"]
bind = _bind_address(settings["host"], settings["port"])
_docs = docs_address(settings)
if _docs:
    bind = [bind, _bind_address(*_docs)]

worker_class = "gevent"
workers = 2 if settings.get("kernel_host") else 1
worker_connections = 64
# 应用须在 gevent worker 完成 monkey patch 后加载。
preload_app = False
