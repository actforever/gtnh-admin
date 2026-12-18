"""从标准输出发布 Server Utilities 事件，按游戏目录持久化消费进度。"""

import json
import re
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field

import gevent
import portalocker

from gtnh_admin.model import database
from gtnh_admin.service.backup_files import BackupError
from gtnh_admin.service.control_service import ControlConflict, ControlError
from gtnh_admin.service.rcon_service import RconServiceError, RconWriteUncertainError
from utils.log import log

_PREFIX = r"^\[\d\d:\d\d:\d\d\] \[[^]]+/INFO\] \[Server Utilities\]: "
_START = re.compile(_PREFIX + r"Suspended world saving in \d+ dimensions for backup$")
_CREATED = re.compile(_PREFIX + r"Created (.+)/backups/([^/\\:]+\.zip) from \1/World$")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class EventBus:
    def __init__(self):
        self.listeners = defaultdict(list)

    def subscribe(self, event, handler):
        self.listeners[event].append(handler)

    def publish(self, event, *args):
        for handler in self.listeners[event]:
            handler(*args)


def parse_line(bus, line):
    line = _ANSI.sub("", line).strip()
    if _START.fullmatch(line):
        bus.publish("backup.started")
    elif match := _CREATED.fullmatch(line):
        bus.publish("backup.created", match[2])


@dataclass
class Progress:
    cursor: str = ""
    waiting: int = 0
    running: int = 0
    files: list = field(default_factory=list)

    @property
    def active(self):
        return self.waiting + self.running + len(self.files)

    def started(self):
        if self.waiting:
            self.waiting -= 1
        self.running += 1

    def created(self, filename):
        if self.running:
            self.running -= 1
        self.files.append(filename)


class BackupMonitor:
    def __init__(self, service, limit):
        self.service = service
        self.limit = limit
        self.workspace = service.workspace
        self.server = str(service.server)
        self.bus = EventBus()
        self.bus.subscribe("stdout", lambda line: parse_line(self.bus, line))
        self.bus.subscribe("backup.started", lambda: self.progress.started())
        self.bus.subscribe("backup.created", lambda name: self.progress.created(name))

    def _save(self):
        p = self.progress
        with database(self.workspace) as db:
            db.execute(
                """INSERT OR REPLACE INTO backup_stream
                (server_dir,cursor,waiting,running,files) VALUES (?,?,?,?,?)""",
                (self.server, p.cursor, p.waiting, p.running, json.dumps(p.files)),
            )

    def _sync(self):
        with database(self.workspace) as db:
            row = db.execute(
                "SELECT * FROM backup_stream WHERE server_dir=?", (self.server,)
            ).fetchone()
        p = self.progress = (
            Progress()
            if not row
            else Progress(
                row["cursor"], row["waiting"], row["running"], json.loads(row["files"])
            )
        )
        before = p.cursor
        for stamp, line in self.service.control.iter_stdout(before):
            if stamp <= before:
                continue
            self.bus.publish("stdout", line)
            p.cursor = max(p.cursor, stamp)
        if p.files:
            # 首次回放可能包含已被 Server Utilities 轮换掉的旧包。
            if row is None:
                p.files = [
                    name
                    for name in p.files
                    if (self.service.server / "backups" / name).exists()
                ]
            self._save()
            ready = {
                item["filename"]
                for item in self.service.list_backups()["backups"]
                if item["status"] == "ready"
            }
            p.files = [name for name in p.files if name not in ready]
        if p.cursor != before or not row or row["files"] != json.dumps(p.files):
            self._save()
        return p

    @contextmanager
    def synchronized(self):
        try:
            with portalocker.Lock(
                self.workspace / "events.lock",
                mode="a",
                timeout=0.5,
                check_interval=0.02,
            ):
                yield self._sync()
        except (BackupError, sqlite3.Error, OSError, portalocker.LockException) as ex:
            raise ControlConflict("备份状态暂时无法确认，请稍后再试") from ex

    def guard(self):
        with self.synchronized() as progress:
            if progress.active:
                raise ControlConflict("快照正在创建，暂时无法执行此操作")

    def submit(self, send):
        with self.synchronized() as p:
            if p.active >= self.limit:
                raise ControlConflict("快照创建任务已达并发上限")
            p.waiting += 1
            self._save()
            try:
                result = send()
            except RconWriteUncertainError:
                # 写入后断线无法证明命令未执行，保留名额等待日志。
                raise
            except RconServiceError:
                p.waiting -= 1
                self._save()
                raise
            if not result["accepted"]:
                p.waiting -= 1
                self._save()
            return result

    def watch(self):
        # 任一 worker 退出后其余 worker 自动接管，操作前也会同步补读。
        failed = False
        while True:
            try:
                with portalocker.Lock(
                    self.workspace / "listener.lock", mode="a", timeout=0
                ):
                    while True:
                        with self.synchronized():
                            pass
                        failed = False
                        gevent.sleep(1)
            except portalocker.exceptions.AlreadyLocked:
                pass
            except ControlError as ex:
                if not failed and not isinstance(
                    ex.__cause__, portalocker.LockException
                ):
                    log.warning("快照日志同步暂时不可用 %s", type(ex).__name__)
                    failed = True
            gevent.sleep(1)
