"""独立内核进程。使用原有强类型路由接收网关请求。"""

from gevent import monkey

if __name__ == "__main__":
    monkey.patch_all()


def main():
    import gevent
    from gevent.pywsgi import WSGIServer

    from app import create_app

    application = create_app()
    if "core" not in application.extensions and application.config.get("GTNH"):
        raise RuntimeError("worker 不允许配置 APP_WORKER_HOST")
    server = WSGIServer(
        (application.config["APP_HOST"], application.config["APP_PORT"]),
        application,
        spawn=64,
    )
    core = application.extensions.get("core")
    if not core:
        server.serve_forever()
        return
    tasks = [
        core.loop,
        core.listener_task,
        core.timer_task,
        gevent.spawn(server.serve_forever),
    ]
    try:
        gevent.wait(tasks, count=1)[0].get()
        raise RuntimeError("内核任务意外退出")
    finally:
        server.stop()
        gevent.killall(tasks)


if __name__ == "__main__":
    main()
