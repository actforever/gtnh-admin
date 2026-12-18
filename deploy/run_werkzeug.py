"""通过 Werkzeug 启动本地开发服务，共用应用配置。"""

# 保留协作式网络等待和后台 greenlet，须在导入应用与 Werkzeug 前 patch。
# ruff: noqa: E402
from gevent import monkey

monkey.patch_all()

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from werkzeug.serving import run_simple

from app import create_app, serve_local_docs

if __name__ == "__main__":
    app = create_app()
    with serve_local_docs(app):
        run_simple(
            app.config["APP_HOST"],
            app.config["APP_PORT"],
            app,
            threaded=True,
            use_reloader=False,
            use_debugger=False,
        )
