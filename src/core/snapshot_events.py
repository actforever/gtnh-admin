"""从标准输出发布 Server Utilities 事件，按游戏目录持久化消费进度。"""

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import portalocker

from model import database
from service.control_service import ControlConflict
from service.rcon_service import RconServiceError, RconWriteUncertainError
from service.snapshot_files import SnapshotError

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


@dataclass
class Progress:
    cursor: str = ""
    creating: int = 0
    running: int = 0
    files: list = field(default_factory=list)

    @property
    def active(self):
        return bool(self.creating or self.running or self.files)

    def started(self):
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

    def parse(self, position, line, initial):
        if _START.fullmatch(line):
            self._event(position)
        elif match := _CREATED.fullmatch(line):
            self._event(position, match[2], initial)

    def _save(self, p, filename=None, metadata=None):
        with database(self.workspace) as db:
            db.execute(
                """INSERT OR REPLACE INTO snapshot_stream
                (server_dir,cursor,running,files) VALUES (?,?,?,?)""",
                (self.server, p.cursor, p.running, json.dumps(p.files)),
            )

            if filename and metadata is not None:
                db.execute(
                    "INSERT INTO snapshot_task "
                    "(server_dir,filename,display_name,description,tags,id,submitted) "
                    "VALUES (?,?,?,?,?,?,unixepoch())",
                    (
                        self.server,
                        filename,
                        metadata.get("display_name") or filename.removesuffix(".zip"),
                        metadata.get("description"),
                        json.dumps(metadata.get("tags", [])),
                        str(UUID(filename.removesuffix(".zip"))),
                    ),
                )
            elif filename:
                db.execute(
                    "DELETE FROM snapshot_task WHERE server_dir=? AND filename=?",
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
                    creating = db.execute(
                        "SELECT count(*) FROM snapshot_task "
                        "WHERE server_dir=? AND state='creating'",
                        (self.server,),
                    ).fetchone()[0]
                if row:
                    yield Progress(
                        row["cursor"],
                        creating,
                        row["running"],
                        json.loads(row["files"]),
                    )
                else:
                    yield Progress(creating=creating)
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
            self.reconcile()

    def reconcile(self):
        with self._locked() as p:
            if not p.files and not p.creating:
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
        with self._locked() as p:
            if p.creating >= self.limit:
                raise ControlConflict(SNAPSHOT_BUSY)
            name = uuid4().hex
            filename = name + ".zip"
            self._save(p, filename, metadata or {})
            try:
                result = send(name)
            except RconWriteUncertainError:
                # 写入后断线无法证明命令未执行，保留名额等待日志。
                raise
            except RconServiceError:
                self._save(p, filename)
                raise
            if not result["accepted"]:
                self._save(p, filename)
            else:
                result["id"] = str(UUID(name))
            return result
