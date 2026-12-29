"""GTNH 标准输出监听。只有内核持锁跟随输出流。"""

import re
import sqlite3
from datetime import datetime, timezone
from time import monotonic

import gevent
import portalocker

from core.signal import Signal
from model import database
from service.control_service import ControlConflict, ControlError
from utils.log import log

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class StdoutListener:
    def __init__(self, control, dispatch):
        self.control = control
        self.dispatch = dispatch
        self.boot = datetime.now(timezone.utc)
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
            initial = not before and not follow
            if initial:
                try:
                    initial = (
                        datetime.fromisoformat(stamp).astimezone(timezone.utc)
                        < self.boot
                    )
                except ValueError:
                    pass
            self.dispatch(
                Signal(
                    "stdout",
                    (
                        current,
                        _ANSI.sub("", line).strip(),
                        initial,
                    ),
                )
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
                self.dispatch(Signal("caught_up"))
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
