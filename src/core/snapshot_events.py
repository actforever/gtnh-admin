"""从标准输出发布 Server Utilities 事件，按游戏目录持久化消费进度。"""

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from time import time
from uuid import UUID, uuid4

import portalocker

from common import events
from model import database
from service.control_service import ControlConflict
from service.rcon_service import RconServiceError, RconWriteUncertainError
from service.snapshot_files import SnapshotConflict, SnapshotError

SNAPSHOT_BUSY = "当前正在创建其他快照"

_PREFIX = r"^\[\d\d:\d\d:\d\d\] \[(?P<thread>[^]]+)/INFO\] \[Server Utilities\]: "
_START = re.compile(_PREFIX + r"Suspended world saving in \d+ dimensions for backup$")
_CREATED = re.compile(
    _PREFIX
    + r"Created (?P<root>.+)/backups/(?P<name>[^/\\:]+\.zip) from (?P=root)/World$"
)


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
    starts: list = field(default_factory=list)
    files: dict = field(default_factory=dict)

    @property
    def active(self):
        return bool(self.creating or self.starts or self.files)

    def created(self, thread):
        for i, (owner, _) in enumerate(self.starts):
            if owner == thread or (
                owner == "Server thread" and thread == "ServerUtilities backup"
            ):
                self.starts.pop(i)
                break


class SnapshotHandler:
    def __init__(self, service, limit, listener):
        self.service = service
        self.limit = limit
        self.workspace = service.workspace
        self.server = str(service.server)
        self.listener = listener
        # 启动时先恢复数据库中的未完成任务，空闲后只由新日志或提交重新激活。
        self.needs_reconcile = True

    def parse(self, position, line, initial):
        if match := _START.fullmatch(line):
            self._event(position, thread=match["thread"])
        elif match := _CREATED.fullmatch(line):
            self._event(position, match["name"], initial, match["thread"])

    def _save(self, p, filename=None, metadata=None, completed=()):
        with database(self.workspace) as db:
            db.execute(
                """INSERT OR REPLACE INTO snapshot_stream
                (server_dir,cursor,starts,files) VALUES (?,?,?,?)""",
                (self.server, p.cursor, json.dumps(p.starts), json.dumps(p.files)),
            )

            for item in completed:
                if not db.execute(
                    "SELECT 1 FROM event WHERE resource_id=? "
                    "AND type='gtnh.snapshot.created'",
                    (item["id"],),
                ).fetchone():
                    events.publish(
                        db,
                        "gtnh.snapshot.created",
                        item["id"],
                        **{
                            k: item[k]
                            for k in ("filename", "size", "display_name", "source")
                        },
                    )
            if filename and metadata is not None:
                display_name = metadata.get("display_name") or filename.removesuffix(
                    ".zip"
                )
                self.service.check_name(db, display_name)
                db.execute(
                    "INSERT INTO snapshot_task "
                    "(server_dir,filename,display_name,description,tags,id,submitted) "
                    "VALUES (?,?,?,?,?,?,unixepoch())",
                    (
                        self.server,
                        filename,
                        display_name,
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

        self.needs_reconcile = True

    @contextmanager
    def _locked(self, *, submitting=False):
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
                        json.loads(row["starts"]),
                        json.loads(row["files"]),
                    )
                else:
                    yield Progress(creating=creating)
        except (SnapshotError, sqlite3.Error, OSError, portalocker.LockException) as ex:
            if submitting and isinstance(ex, SnapshotConflict):
                raise
            raise ControlConflict("快照状态暂时无法确认，请稍后再试") from ex

    def _event(self, position, filename=None, initial=False, thread=None):
        with self._locked() as p:
            # 兼容升级前仅含时间戳的游标，旧批次已处理该时间戳下的全部行。
            if position <= p.cursor or p.cursor == position.partition("#")[0]:
                return
            p.cursor = position
            try:
                stamp = int(
                    datetime.fromisoformat(position.partition("#")[0]).timestamp()
                )
            except ValueError:
                stamp = int(time())
            if filename is None:
                p.starts.append([thread, stamp])
            else:
                p.created(thread)
                if not initial or (self.service.server / "backups" / filename).exists():
                    p.files[filename] = -stamp if initial else stamp
            self._save(p)
        if filename and not initial:
            self.reconcile()

    def reconcile(self):
        with self._locked() as p:
            cutoff = int(time()) - self.service.create_timeout
            starts = [entry for entry in p.starts if entry[1] > cutoff]
            if not p.files and not p.creating and starts == p.starts:
                self.needs_reconcile = bool(starts)
                return
            rows, writing = self.service.scan_archives()
            ready = {item["filename"] for item in rows if item["status"] == "ready"}
            pending = {
                name: stamp
                for name, stamp in p.files.items()
                if name not in ready and abs(stamp) > cutoff
            }
            # 日志过期时仍在写入的 ZIP，下一轮必须再次校验。
            for name in writing:
                pending.setdefault(name, 0)
            if starts != p.starts or pending != p.files:
                completed = [
                    self.service._snapshot_item(row)
                    for row in rows
                    if row["status"] == "ready" and p.files.get(row["filename"], 0) > 0
                ]
                p.starts = starts
                p.files = pending
                self._save(p, completed=completed)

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
        if metadata and metadata.get("display_name"):
            self.service.scan_archives()
        with self._locked(submitting=True) as p:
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
