"""Gunicorn 与 Flask 本地入口使用同一套应用配置。"""

from utils.config import load_config

settings = load_config()["app"]
host = settings["host"]
if ":" in host:
    host = f"[{host}]"
bind = f"{host}:{settings['port']}"

worker_class = "gevent"
workers = 2
worker_connections = 64
# 应用须在 gevent worker 完成 monkey patch 后加载。
preload_app = False
