"""识别 GTNH 服务阶段，跨 worker 共享最近一次有效转换。"""

import re
import sqlite3
from datetime import datetime, timezone
from uuid import uuid4

from model import database

_MARKER = re.compile(
    r"^\[\d\d:\d\d:\d\d\] \[(Server thread|Server Shutdown Thread)/INFO\]"
    r"(?: \[minecraft/MinecraftServer\])?: (.+)$"
)
_DONE = re.compile(r'Done \(\d+(?:\.\d+)?s\)! For help, type "help" or "\?"')


class LifecycleHandler:
    def __init__(self, workspace, subscriptions):
        self.workspace = workspace
        self.subscriptions = subscriptions
        self.boot = datetime.now(timezone.utc)

    def track(self, kind, task):
        uid = str(uuid4())
        phase = "stopped" if kind == "server.stop" else "started"
        with database(self.workspace) as db:
            db.execute(
                "INSERT INTO server_request VALUES(?,?,?)",
                (uid, phase, datetime.now(timezone.utc).isoformat()),
            )

        def finish(job):
            if job.successful() and (job.value or {}).get("status") == "succeeded":
                return
            with self.subscriptions.transaction(database(self.workspace)) as (db, emit):
                if db.execute("DELETE FROM server_request WHERE id=?", (uid,)).rowcount:
                    emit("gtnh.server.unconfirmed", uid)

        if task is not None:
            task.link(finish)
        return uid

    def observe(self, exit_info):
        with self.subscriptions.transaction(database(self.workspace)) as (db, emit):
            for row in db.execute("""DELETE FROM server_request
                WHERE unixepoch(submitted)<unixepoch()-1800 RETURNING id""").fetchall():
                emit("gtnh.server.unconfirmed", row["id"])
            if not exit_info or not exit_info[0]:
                return
            stamp, abnormal = exit_info
            changed = db.execute(
                """INSERT INTO server_exit VALUES(1,?)
                 ON CONFLICT(id) DO UPDATE SET stamp=excluded.stamp
                 WHERE stamp<excluded.stamp""",
                (stamp,),
            )
            if (
                changed.rowcount
                and datetime.fromisoformat(stamp).astimezone(timezone.utc) >= self.boot
            ):
                self._publish(db, emit, "crashed" if abnormal else "stopped", stamp)

    def _publish(self, db, emit, phase, position):
        ids = []
        if phase in ("started", "stopped", "crashed"):
            stamp = (
                datetime.fromisoformat(position.partition("#")[0])
                .astimezone(timezone.utc)
                .isoformat()
            )
            expected = "stopped" if phase == "crashed" else phase
            ids = [
                row["id"]
                for row in db.execute(
                    """DELETE FROM server_request
                     WHERE phase=? AND submitted<=? RETURNING id""",
                    (expected, stamp),
                )
            ]
            if phase == "crashed" and ids:
                phase = "stopped"
        emit("gtnh.server." + phase, position, operation_ids=ids)

    def parse(self, position, line, initial=False):
        match = _MARKER.fullmatch(line)
        if not match:
            return
        thread, message = match.groups()
        if message == "Stopping server":
            self.record(position, "stopping", initial)
        elif thread == "Server thread":
            if _DONE.fullmatch(message):
                return self.record(position, "started", initial)
            elif message.startswith("Starting minecraft server version "):
                self.record(position, "starting", initial)

    def record(self, position, phase, initial=False):
        with self.subscriptions.transaction(database(self.workspace)) as (db, emit):
            changed = db.execute(
                """INSERT INTO service_phase VALUES (1, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     position=excluded.position,phase=excluded.phase
                   WHERE position < excluded.position""",
                (position, phase),
            )
            if changed.rowcount and not initial:
                self._publish(db, emit, phase, position)
        return bool(changed.rowcount)


def running_phase(workspace, started_at):
    if not started_at:
        return "starting"
    try:
        with database(workspace) as db:
            row = db.execute(
                "SELECT position,phase FROM service_phase WHERE id=1"
            ).fetchone()
        if row:
            stamp = row["position"].partition("#")[0]
            if datetime.fromisoformat(stamp) >= datetime.fromisoformat(started_at):
                return row["phase"]
    except (sqlite3.Error, ValueError, TypeError):
        return "unavailable"
    return "starting"
