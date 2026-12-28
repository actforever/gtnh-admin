"""按递增游标读取的业务事件。调用方在状态变更的事务中发布。"""

import json


def initialize(db):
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
