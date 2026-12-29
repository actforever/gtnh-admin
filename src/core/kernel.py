"""单个 GTNH 实例的运行上下文和信号入口。"""

import sqlite3
from enum import Enum
from time import monotonic

import gevent
from gevent.event import AsyncResult
from gevent.queue import Queue

from common import events
from core.lifecycle_events import LifecycleHandler
from core.signal import Signal
from core.snapshot_events import SNAPSHOT_BUSY, SnapshotHandler, submission_lock
from core.stdout import StdoutListener
from model import database
from service import rcon_service
from service.control_service import ControlConflict, ControlError, DockerGTNHControl
from service.snapshot_service import GTNHSnapshotService, SnapshotNotConfigured
from utils.log import log


class Window(Enum):
    IDLE = "idle"
    SUBMITTING = "submitting"
    RESTORING = "restoring"


class Kernel:
    def __init__(self, config, workspace):
        self.config = config
        self.workspace = workspace
        server = config["server"]
        self.control = DockerGTNHControl(
            server,
            workspace,
            engine_timeout=server["driver"]["config"]["engine"]["timeout"],
            control_timeout=server["timeout"],
        )
        settings = config["snapshot"]
        self.snapshot = GTNHSnapshotService(
            self.control, settings["server_dir"], workspace, settings["max_pre_restore"]
        )
        self.snapshot.startup_timeout = server.get("startup_timeout", 600)
        self.snapshot.create_timeout = settings["create_timeout"]
        self.subscriptions = events.Subscriptions()
        self.lifecycle = LifecycleHandler(workspace, self.subscriptions)
        self.start_check = self.snapshot.start_requested
        self.subscriptions.subscribe(
            ("gtnh.server.started", "gtnh.server.stopped", "gtnh.server.crashed"),
            self.start_check.set,
        )
        self.last_container = None
        self.listener = StdoutListener(self.control, self.dispatch)
        self.observed_start = object()  # 首次观测也要通知，包括当前没有容器。
        self.subscriptions.subscribe(("container.instance",), self.listener.switch)
        if self.snapshot.server:
            self.snapshot.monitor = SnapshotHandler(
                self.snapshot, settings["max_concurrent"], self.listener
            )
            self.control.snapshot_guard = self.snapshot.monitor.guard
        self.window = Window.IDLE
        self.owner = None
        self.inbox = Queue()
        self.loop = None

    def start(self):
        self.loop = gevent.spawn(self._run)
        self.listener_task = gevent.spawn(self.listener.watch)
        self.timer_task = gevent.spawn(self._schedule)

    def _schedule(self):
        cleanup = tick = 0
        while True:
            now = monotonic()
            if now >= cleanup:
                try:
                    with database(self.workspace) as db:
                        events.prune(db)
                except sqlite3.Error as ex:
                    log.warning("事件清理暂时不可用 %s", type(ex).__name__)
                cleanup = now + 3600
            periodic = now >= tick
            try:
                self.dispatch(Signal("server.observe"))
            except (ControlError, sqlite3.Error) as ex:
                # 核对失败时保留补偿机会，避免故障期间立即重试。
                self.last_container = None
                log.warning("状态检查暂时不可用 %s", type(ex).__name__)
            if periodic:
                try:
                    self.dispatch(Signal("tick"))
                except (ControlError, sqlite3.Error) as ex:
                    log.warning("快照检查暂时不可用 %s", type(ex).__name__)
                tick = monotonic() + 5
            self.start_check.wait(timeout=max(0, tick - monotonic()))

    def _observe_server(self):
        requested = self.start_check.is_set()
        self.start_check.clear()
        exit_info, startup_id, state = self.control.observe()
        # Docker I/O 期间可能刚登记了新恢复，不能把旧观测应用到新任务。
        stale = self.start_check.is_set()
        if startup_id != self.observed_start:
            self.subscriptions.notify("container.instance", startup_id)
            self.observed_start = startup_id
        self.lifecycle.observe(exit_info)
        identity = (startup_id, state.name)
        if stale:
            return
        if requested or self.start_check.is_set() or identity != self.last_container:
            self.start_check.clear()
            pending = self.snapshot.pending_start()
            if pending:
                phase = (
                    self.control.running_phase(state) if state.running else state.name
                )
                self.snapshot.observe_start(pending, startup_id, phase)
                if phase == "unavailable":
                    self.last_container = None
                    return
        self.last_container = identity

    def _run(self):
        while True:
            signal, reply = self.inbox.get()
            try:
                self._transition(signal)
            except ControlConflict as ex:
                reply.set_exception(ex)
            else:
                reply.set()

    def _transition(self, signal):
        # 决策不执行 I/O，耗时操作在发起信号的 greenlet 执行。
        if signal.kind == "window.release":
            if self.owner is signal.args[0]:
                self.window = Window.IDLE
                self.owner = None
        elif signal.kind in ("snapshot.create", "snapshot.restore"):
            if self.window != Window.IDLE:
                if (
                    self.window == Window.SUBMITTING
                    and signal.kind == "snapshot.create"
                ):
                    raise ControlConflict(SNAPSHOT_BUSY)
                raise ControlConflict("服务生命周期正在维护，请稍后再试")
            self.owner = signal
            self.window = (
                Window.SUBMITTING
                if signal.kind == "snapshot.create"
                else Window.RESTORING
            )

    def _admit(self, signal):
        if self.loop is None:
            self._transition(signal)
            return
        reply = AsyncResult()
        self.inbox.put((signal, reply))
        reply.get()

    def dispatch(self, signal: Signal):
        if signal.kind not in ("snapshot.create", "snapshot.restore"):
            self._admit(signal)
            return self._execute(signal)
        release = Signal("window.release", (signal,))
        deferred = False
        try:
            self._admit(signal)
            if signal.kind == "snapshot.create":
                return self._create(*signal.args)
            result = self.snapshot.restore(*signal.args)
            self.snapshot.task.link(lambda _: self._admit(release))
            deferred = True
            return result
        finally:
            if not deferred:
                self._admit(release)

    def _execute(self, signal):
        kind, args = signal.kind, signal.args
        monitor = self.snapshot.monitor
        match kind:
            case "events.list":
                with database(self.workspace) as db:
                    return events.page(db, **args[0])
            case "stdout":
                position, line, initial = args
                started = self.lifecycle.parse(position, line, initial)
                if initial and started:
                    # 初次补读只修复本地阶段，不向外部订阅者重放历史通知。
                    self.start_check.set()
                if monitor:
                    monitor.parse(position, line, initial)
            case "tick" | "caught_up":
                if monitor and (kind == "caught_up" or monitor.needs_reconcile):
                    monitor.reconcile()
            case "snapshot.list":
                return self.snapshot.list_snapshots()
            case "snapshot.delete":
                return self.snapshot.delete(*args)
            case "snapshot.metadata":
                return self.snapshot.update_metadata(*args)
            case "snapshot.status":
                return self.snapshot.status(**args[0])
            case "server.observe":
                self._observe_server()
            case "server.logs":
                return self.control.logs(**args[0])
            case (
                "server.start"
                | "server.stop"
                | "server.restart"
                | "server.cleanup"
                | "server.validate"
                | "server.status"
                | "server.info"
            ):
                result = getattr(self.control, kind.split(".")[1])()
                if kind in (
                    "server.start",
                    "server.stop",
                    "server.restart",
                ) and result.get("accepted"):
                    result["operation_id"] = self.lifecycle.track(
                        kind, self.control.task
                    )
                return result
            case "rcon.list":
                return rcon_service.get_online_players(self.config["rcon"])
            case "rcon.info":
                return rcon_service.get_rcon_info(self.config["rcon"])
            case "whitelist.list":
                return rcon_service.get_whitelist(self.config["rcon"])
            case "whitelist.add" | "whitelist.remove":
                write = (
                    rcon_service.add_whitelist_player
                    if kind == "whitelist.add"
                    else rcon_service.remove_whitelist_player
                )
                with self.control.maintenance_window(shared=True):
                    return write(self.config["rcon"], *args)
            case _:
                raise ValueError("未知信号")

    def _create(self, metadata):
        with submission_lock(self.workspace), self.control.maintenance_window():
            monitor = self.snapshot.monitor
            if monitor is None:
                raise SnapshotNotConfigured("尚未配置 GTNH 快照目录")
            self.listener.sync()
            status = self.control.status()
            if not status["ready"]:
                raise ControlConflict(status["message"])
            return monitor.submit(
                lambda name: rcon_service.create_snapshot(self.config["rcon"], name),
                metadata,
            )
