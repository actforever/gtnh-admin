"""GTNH 标准输出监听。每个 worker 有独立总线，只有持锁者跟随输出流。"""

import re
import sqlite3
from collections import defaultdict
from time import monotonic

import gevent
import portalocker

from gtnh_admin.model import database
from gtnh_admin.service.control_service import ControlConflict, ControlError
from utils.log import log

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class EventBus:
    def __init__(self):
        self.listeners = defaultdict(list)

    def subscribe(self, event, handler):
        self.listeners[event].append(handler)

    def publish(self, event, *args):
        for handler in self.listeners[event]:
            handler(*args)


class StdoutListener:
    def __init__(self, control, bus):
        self.control = control
        self.bus = bus
        self.workspace = control.workspace

    def _cursor(self):
        with database(self.workspace) as db:
            row = db.execute("SELECT cursor FROM stdout_cursor WHERE id=1").fetchone()
            return row["cursor"] if row else ""

    def _checkpoint(self, position):
        with database(self.workspace) as db:
            db.execute(
                """INSERT INTO stdout_cursor VALUES (1, ?)
                   ON CONFLICT(id) DO UPDATE SET cursor=excluded.cursor
                   WHERE cursor < excluded.cursor""",
                (position,),
            )

    def _read(self, follow):
        before = self._cursor()
        position = before
        last_save = monotonic()
        previous = ""
        ordinal = 0
        since = before.partition("#")[0]
        stream = (
            self.control.iter_stdout(since, follow=True)
            if follow
            else self.control.iter_stdout(since)
        )
        for stamp, line in stream:
            # Docker 同一时间戳可能对应多行，重连时从整秒回放。
            ordinal = ordinal + 1 if stamp == previous else 1
            previous = stamp
            current = f"{stamp}#{ordinal:010d}"
            if current <= before:
                continue
            self.bus.publish(
                "stdout",
                current,
                _ANSI.sub("", line).strip(),
                not before and not follow,
            )
            position = max(position, current)
            if follow and monotonic() - last_save >= 30:
                self._checkpoint(position)
                last_save = monotonic()
        if position != before:
            self._checkpoint(position)

    def _catch_up(self):
        try:
            with portalocker.Lock(
                self.workspace / "replay.lock",
                mode="a",
                timeout=0.5,
                check_interval=0.02,
            ):
                self._read(False)
                self.bus.publish("stdout.caught_up")
        except (ControlError, sqlite3.Error, OSError, portalocker.LockException) as ex:
            return ex

    def sync(self):
        """只在写入前要求一次有限补读，长连接不持有请求的锁。"""
        error = gevent.spawn(self._catch_up).get()
        if error:
            raise ControlConflict("服务日志状态暂时无法确认，请稍后再试") from error

    def watch(self):
        failed = False
        delay = 1
        while True:
            try:
                with portalocker.Lock(
                    self.workspace / "listener.lock", mode="a", timeout=0
                ):
                    self.sync()
                    while True:
                        started = monotonic()
                        self._read(True)
                        failed = False
                        delay = 1 if monotonic() - started >= 5 else min(5, delay * 2)
                        gevent.sleep(delay)
            except portalocker.exceptions.AlreadyLocked:
                gevent.sleep(1)
                continue
            except (
                ControlError,
                sqlite3.Error,
                OSError,
                portalocker.LockException,
            ) as ex:
                if not failed:
                    log.warning("标准输出监听暂时不可用 %s", type(ex).__name__)
                    failed = True
            gevent.sleep(delay)
            delay = min(5, delay * 2)
