"""从标准输出发布 Server Utilities 事件，按游戏目录持久化消费进度。"""

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import uuid4

import gevent
import portalocker

from gtnh_admin.model import database
from gtnh_admin.service.control_service import ControlConflict
from gtnh_admin.service.rcon_service import RconServiceError, RconWriteUncertainError
from gtnh_admin.service.snapshot_files import SnapshotError

SNAPSHOT_BUSY = "当前正在创建其他快照"

_PREFIX = r"^\[\d\d:\d\d:\d\d\] \[[^]]+/INFO\] \[Server Utilities\]: "
_START = re.compile(_PREFIX + r"Suspended world saving in \d+ dimensions for backup$")
_CREATED = re.compile(_PREFIX + r"Created (.+)/backups/([^/\\:]+\.zip) from \1/World$")


@contextmanager
def submission_lock(workspace):
    """在抢占维护锁前区分其他 worker 的快照提交和真正的生命周期维护。"""
    lock = portalocker.Lock(workspace / "snapshot-submit.lock", mode="a", timeout=0)
    try:
        lock.acquire()
    except portalocker.exceptions.AlreadyLocked as ex:
        raise ControlConflict(SNAPSHOT_BUSY) from ex
    except (portalocker.LockException, OSError) as ex:
        raise ControlConflict("快照状态暂时无法确认，请稍后再试") from ex
    try:
        yield
    finally:
        lock.release()


def parse_line(bus, position, line, initial):
    if _START.fullmatch(line):
        bus.publish("snapshot.started", position)
    elif match := _CREATED.fullmatch(line):
        bus.publish("snapshot.created", position, match[2], initial)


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


class SnapshotHandler:
    def __init__(self, service, limit, listener):
        self.service = service
        self.limit = limit
        self.workspace = service.workspace
        self.server = str(service.server)
        self.listener = listener
        self.retry = None
        bus = listener.bus
        bus.subscribe("stdout", lambda *args: parse_line(bus, *args))
        bus.subscribe("snapshot.started", self._event)
        bus.subscribe("snapshot.created", self._event)
        bus.subscribe("stdout.caught_up", self._index_pending)

    def _save(self, p, filename=None, metadata=None):
        with database(self.workspace) as db:
            db.execute(
                """INSERT OR REPLACE INTO snapshot_stream
                (server_dir,cursor,waiting,running,files) VALUES (?,?,?,?,?)""",
                (self.server, p.cursor, p.waiting, p.running, json.dumps(p.files)),
            )

            if filename and metadata is not None:
                db.execute(
                    "INSERT INTO snapshot_pending_name "
                    "(server_dir,filename,display_name,description,tags) "
                    "VALUES (?,?,?,?,?)",
                    (
                        self.server,
                        filename,
                        metadata.get("display_name") or filename.removesuffix(".zip"),
                        metadata.get("description"),
                        json.dumps(metadata.get("tags", [])),
                    ),
                )
            elif filename:
                db.execute(
                    "DELETE FROM snapshot_pending_name "
                    "WHERE server_dir=? AND filename=?",
                    (self.server, filename),
                )

    @contextmanager
    def _locked(self):
        try:
            with portalocker.Lock(
                self.workspace / "events.lock",
                mode="a",
                timeout=0.5,
                check_interval=0.02,
            ):
                with database(self.workspace) as db:
                    row = db.execute(
                        "SELECT * FROM snapshot_stream WHERE server_dir=?",
                        (self.server,),
                    ).fetchone()
                if row:
                    yield Progress(
                        row["cursor"],
                        row["waiting"],
                        row["running"],
                        json.loads(row["files"]),
                    )
                else:
                    yield Progress()
        except (SnapshotError, sqlite3.Error, OSError, portalocker.LockException) as ex:
            raise ControlConflict("快照状态暂时无法确认，请稍后再试") from ex

    def _event(self, position, filename=None, initial=False):
        with self._locked() as p:
            # 兼容升级前仅含时间戳的游标，旧批次已处理该时间戳下的全部行。
            if position <= p.cursor or p.cursor == position.partition("#")[0]:
                return
            p.cursor = position
            if filename is None:
                p.started()
            else:
                p.created(filename)
                if (
                    initial
                    and not (self.service.server / "backups" / filename).exists()
                ):
                    p.files.pop()
            self._save(p)
        if filename and not initial:
            self._index_pending()

    def _index_pending(self):
        with self._locked() as p:
            if not p.files:
                return
            ready = {
                item["filename"]
                for item in self.service.sync_archives()
                if item["status"] == "ready"
            }
            pending = [name for name in p.files if name not in ready]
            if pending != p.files:
                p.files = pending
                self._save(p)
            if pending and (self.retry is None or self.retry.ready()):
                self.retry = gevent.spawn_later(1, self._retry)

    def _retry(self):
        self.retry = None
        try:
            self._index_pending()
        except ControlConflict:
            self.retry = gevent.spawn_later(1, self._retry)

    @contextmanager
    def synchronized(self):
        self.listener.sync()
        with self._locked() as p:
            yield p

    def guard(self):
        with self.synchronized() as progress:
            if progress.active:
                raise ControlConflict("快照正在创建，暂时无法执行此操作")

    def submit(self, send, metadata=None):
        with self.synchronized() as p:
            if p.active >= self.limit:
                raise ControlConflict(SNAPSHOT_BUSY)
            name = uuid4().hex
            filename = name + ".zip"
            p.waiting += 1
            self._save(p, filename, metadata or {})
            try:
                result = send(name)
            except RconWriteUncertainError:
                # 写入后断线无法证明命令未执行，保留名额等待日志。
                raise
            except RconServiceError:
                p.waiting -= 1
                self._save(p, filename)
                raise
            if not result["accepted"]:
                p.waiting -= 1
                self._save(p, filename)
            return result
