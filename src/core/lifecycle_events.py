"""识别 GTNH 服务阶段，跨 worker 共享最近一次有效转换。"""

import re
import sqlite3
from datetime import datetime

from common import events
from model import database

_MARKER = re.compile(
    r"^\[\d\d:\d\d:\d\d\] \[(Server thread|Server Shutdown Thread)/INFO\]"
    r"(?: \[minecraft/MinecraftServer\])?: (.+)$"
)
_DONE = re.compile(r'Done \(\d+(?:\.\d+)?s\)! For help, type "help" or "\?"')


class LifecycleHandler:
    def __init__(self, workspace):
        self.workspace = workspace

    def parse(self, position, line):
        match = _MARKER.fullmatch(line)
        if not match:
            return
        thread, message = match.groups()
        if message == "Stopping server":
            self.record(position, "stopping")
        elif thread == "Server thread":
            if _DONE.fullmatch(message):
                self.record(position, "started")
            elif message.startswith("Starting minecraft server version "):
                self.record(position, "starting")

    def record(self, position, phase):
        with database(self.workspace) as db:
            changed = db.execute(
                """INSERT INTO service_phase VALUES (1, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     position=excluded.position,phase=excluded.phase
                   WHERE position < excluded.position""",
                (position, phase),
            )
            if changed.rowcount:
                events.publish(db, "gtnh.server." + phase, position)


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
