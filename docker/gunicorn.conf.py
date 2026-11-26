"""Gunicorn 与 Flask 本地入口使用同一套应用配置。"""

from utils.config import load_config

settings = load_config()["app"]
host = settings["host"]
if ":" in host:
    host = f"[{host}]"
bind = f"{host}:{settings['port']}"
