"""按递增游标读取的业务事件。调用方在状态变更的事务中发布。"""

import json
from uuid import uuid4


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
