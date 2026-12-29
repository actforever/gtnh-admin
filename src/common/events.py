"""按递增游标读取的业务事件。调用方在状态变更的事务中发布。"""

import json
from contextlib import contextmanager
from uuid import uuid4


class Subscriptions:
    """内核内按主题唤醒订阅者。仅转发已提交的事件，历史读取仍走 event 表。"""

    def __init__(self):
        self.listeners = {}

    def subscribe(self, topics, wake):
        for topic in topics:
            self.listeners.setdefault(topic, []).append(wake)

    def notify(self, topic, *args):
        """仅用于内核内部观测，不写入对外的业务事件流。"""
        for callback in self.listeners.get(topic, ()):
            callback(*args)

    @contextmanager
    def transaction(self, connection):
        wakeups = set()
        with connection as db:

            def emit(topic, resource_id, **payload):
                publish(db, topic, resource_id, **payload)
                wakeups.update(self.listeners.get(topic, ()))

            yield db, emit
        for wake in wakeups:
            wake()


def initialize(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS event_stream "
        "(id INTEGER PRIMARY KEY, uid TEXT NOT NULL)"
    )
    db.execute("INSERT OR IGNORE INTO event_stream VALUES (1,?)", (str(uuid4()),))
    db.execute("""CREATE TABLE IF NOT EXISTS event (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT NOT NULL,
        resource_id TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")


def publish(db, topic, resource_id, **payload):
    db.execute(
        "INSERT INTO event(type,resource_id,payload) VALUES (?,?,?)",
        (topic, resource_id, json.dumps(payload, ensure_ascii=False)),
    )


def read_after(db, cursor, limit=50):
    rows = db.execute(
        "SELECT * FROM event WHERE id > ? ORDER BY id LIMIT ?", (cursor, limit)
    )
    return [dict(row, payload=json.loads(row["payload"])) for row in rows]


def prune(db):
    db.execute("DELETE FROM event WHERE created_at < datetime('now', '-7 days')")


def page(db, after=None, limit=50):
    db.execute("BEGIN")
    uid = db.execute("SELECT uid FROM event_stream WHERE id=1").fetchone()[0]
    last = db.execute("SELECT seq FROM sqlite_sequence WHERE name='event'").fetchone()
    latest = last[0] if last else 0
    first = db.execute("SELECT min(id) FROM event").fetchone()[0] or latest + 1
    cursor = latest if after is None else after
    reset = cursor < first - 1 or cursor > latest
    if reset:
        cursor = latest
    rows = read_after(db, cursor, limit + 1)
    return dict(
        stream_id=uid,
        events=rows[:limit],
        next_cursor=rows[min(limit, len(rows)) - 1]["id"] if rows else cursor,
        has_more=len(rows) > limit,
        reset=reset,
        latest=latest,
    )
