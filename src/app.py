"""Flask 应用工厂及 gevent 本地启动入口。"""

# 本地入口须先 patch 再导入 Flask 和网络依赖；普通导入交由 Gunicorn worker 处理。
# ruff: noqa: E402
if __name__ == "__main__":
    from gevent import monkey

    monkey.patch_all()

from contextlib import contextmanager
from socket import getaddrinfo

from flask import Flask, abort, request
from flask_smorest import Api
from werkzeug.exceptions import HTTPException

from common.http.api_response import error
from common.http.schemas import TRACE_ID_HEADERS, ApiResponseSchema
from utils.config import docs_address, load_config
from utils.log import configure_logging, log
from utils.runtime import init_runtime
from utils.trace_context import get_trace_id


def create_app() -> Flask:
    config = load_config()
    runtime = init_runtime()
    settings = config["app"]
    configure_logging()
    app = Flask(__name__)
    app.name = settings["name"]
    app.logger = log
    app.config.update(
        API_TITLE=settings["name"],
        APP_HOST=settings["host"],
        APP_PORT=settings["port"],
        API_VERSION="v1",
        OPENAPI_VERSION="3.0.3",
        OPENAPI_URL_PREFIX="/" if settings["docs"]["enabled"] else None,
        OPENAPI_JSON_PATH="api/v1/openapi.json",
        OPENAPI_SWAGGER_UI_PATH="/docs",
        OPENAPI_SWAGGER_UI_URL="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/",
        OPENAPI_SWAGGER_UI_CONFIG={"deepLinking": True, "validatorUrl": None},
    )
    address = docs_address(settings)
    app.config["DOCS_ADDRESS"] = address
    if address:
        app.config["OPENAPI_SWAGGER_UI_CONFIG"]["supportedSubmitMethods"] = []
        host, port = address
        same_port = port == settings["port"]
        hosts = {item[4][0] for item in getaddrinfo(host, port)} if same_port else set()

        @app.before_request
        def isolate_docs():
            # 只信任监听器提供的标记或实际套接字，不能按客户端 Host 头分流。
            sock = request.environ.get("gunicorn.socket")
            if sock is not None:
                local_host, local_port = sock.getsockname()[:2]
                is_docs = local_port == port and (not same_port or local_host in hosts)
            else:
                is_docs = request.environ.get("redstinger.docs", False)
            if is_docs != (request.blueprint == "api-docs"):
                abort(404)

    api = Api()
    api.ERROR_SCHEMA = ApiResponseSchema
    api.init_app(app)
    # 在 Blueprint 引用前补充默认错误响应的追踪头文档。
    api.spec.components.response(
        api.DEFAULT_ERROR_RESPONSE_NAME,
        {
            "description": "HTTP 错误响应",
            "content": {"application/json": {"schema": ApiResponseSchema}},
            "headers": TRACE_ID_HEADERS,
        },
        lazy=True,
    )
    # 判断开关后再导入，禁用模块的依赖和导入副作用不能影响应用启动。
    if config["health_check"]["enabled"]:
        from health_check.api import bp as health_check_bp

        api.register_blueprint(health_check_bp, url_prefix="/api/v1")
    if config["gtnh"]["enabled"]:
        app.config["GTNH"] = config["gtnh"]
        from gtnh_admin.api.control_api import bp as control_bp
        from gtnh_admin.api.rcon_api import bp as rcon_bp
        from gtnh_admin.api.snapshot_api import bp as snapshot_bp
        from gtnh_admin.service.control_service import DockerGTNHControl
        from gtnh_admin.service.snapshot_service import GTNHSnapshotService

        control = config["gtnh"]["control"]
        app.extensions["gtnh_control"] = DockerGTNHControl(
            control,
            runtime / "gtnh",
            engine_timeout=control["driver"]["config"]["engine"]["timeout"],
            control_timeout=control["timeout"],
        )
        app.extensions["gtnh_snapshot"] = GTNHSnapshotService(
            app.extensions["gtnh_control"],
            config["gtnh"]["snapshot"]["server_dir"],
            runtime / "gtnh",
            config["gtnh"]["snapshot"]["max_pre_restore"],
        )
        from gevent import monkey, spawn

        from gtnh_admin.service.lifecycle_events import LifecycleHandler
        from gtnh_admin.service.snapshot_events import SnapshotHandler
        from gtnh_admin.service.stdout import EventBus, StdoutListener

        controller = app.extensions["gtnh_control"]
        bus = app.extensions["gtnh_events"] = EventBus()
        listener = app.extensions["gtnh_stdout"] = StdoutListener(controller, bus)
        LifecycleHandler(controller.workspace, bus)
        snapshot = app.extensions["gtnh_snapshot"]
        if snapshot.server:
            snapshot.monitor = SnapshotHandler(
                snapshot, config["gtnh"]["snapshot"]["max_concurrent"], listener
            )
            controller.snapshot_guard = snapshot.monitor.guard
        if monkey.is_module_patched("socket"):
            spawn(listener.watch)
        api.register_blueprint(control_bp, url_prefix="/api/v1")
        api.register_blueprint(snapshot_bp, url_prefix="/api/v1")
        api.register_blueprint(rcon_bp, url_prefix="/api/v1/gtnh")

    @app.after_request
    def add_trace_header(response):
        """统一返回当前请求的追踪头，响应正文不包含 trace_id。"""
        response.headers["X-Trace-ID"] = get_trace_id()
        return response

    @app.errorhandler(HTTPException)
    def handle_http_error(ex):
        # 保留 405 的 Allow 等原始头，仅替换错误正文。
        response = ex.get_response()
        status = ex.code or 500
        details = getattr(ex, "data", {}) or {}
        validation_errors = details.get("errors", details.get("messages"))
        data = {"errors": validation_errors} if validation_errors else None
        if status >= 500:
            message, data = "服务器内部错误", None
        else:
            message = details.get("message", ex.description)
        response.set_data(app.json.dumps(error(status, message, data)))
        response.content_type = "application/json"
        return response

    return app


@contextmanager
def serve_local_docs(app):
    address = app.config["DOCS_ADDRESS"]
    if not address:
        yield
        return

    from gevent.pywsgi import WSGIServer

    server = WSGIServer(address, app, spawn=64, environ={"redstinger.docs": True})
    server.start()
    try:
        yield server
    finally:
        server.stop()


if __name__ == "__main__":
    from gevent.pywsgi import WSGIServer

    app = create_app()
    server = WSGIServer((app.config["APP_HOST"], app.config["APP_PORT"]), app, spawn=64)
    with serve_local_docs(app):
        server.serve_forever()
