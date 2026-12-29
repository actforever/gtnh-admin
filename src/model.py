"""GTNH 本地 SQLite 数据库。每次事务独立连接，不跨线程共享。"""

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from common import events


@contextmanager
def database(workspace: Path):
    with closing(sqlite3.connect(workspace / "data.db", timeout=2)) as db, db:
        db.row_factory = sqlite3.Row
        yield db


def init_database(workspace: Path):
    with database(workspace) as db:
        db.execute("BEGIN IMMEDIATE")
        events.initialize(db)
        db.execute("""CREATE TABLE IF NOT EXISTS server_request (
            id TEXT PRIMARY KEY, phase TEXT NOT NULL, submitted TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS server_exit (
            id INTEGER PRIMARY KEY, stamp TEXT NOT NULL)""")
        tables = {
            r["name"]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for old, new in (
            ("snapshot_pending_name", "snapshot_task"),
            ("backups", "snapshot"),
            ("backup", "snapshot"),
            ("backup_history", "snapshot_restore"),
            ("backup_stream", "snapshot_stream"),
            ("restore_operations", "snapshot_restore"),
        ):
            if old in tables:
                if new in tables:
                    raise sqlite3.DatabaseError(
                        f"新旧表 {old} 和 {new} 同时存在，请人工核对"
                    )
                db.execute(f"ALTER TABLE {old} RENAME TO {new}")
                tables.add(new)
        db.execute("""
            CREATE TABLE IF NOT EXISTS snapshot (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL UNIQUE,
                identity TEXT NOT NULL,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                status TEXT NOT NULL,
                display_name TEXT,
                description TEXT
            )""")
        db.execute("""
            CREATE TABLE IF NOT EXISTS snapshot_restore (
                id TEXT PRIMARY KEY,
                server_dir TEXT NOT NULL,
                snapshot_id TEXT NOT NULL,
                source_id TEXT,
                state TEXT NOT NULL,
                step INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                restart_after INTEGER NOT NULL DEFAULT 0
            );
        """)
        if "created_at" not in {
            r["name"] for r in db.execute("PRAGMA table_info(snapshot_restore)")
        }:
            db.execute("ALTER TABLE snapshot_restore ADD COLUMN created_at TEXT")
            db.execute("ALTER TABLE snapshot_restore ADD COLUMN snapshot_key TEXT")
            db.execute(
                "ALTER TABLE snapshot_restore ADD COLUMN expired "
                "INTEGER NOT NULL DEFAULT 0"
            )
        snapshot_columns = {
            r["name"] for r in db.execute("PRAGMA table_info(snapshot)")
        }
        if "kind" not in snapshot_columns:
            db.execute(
                "ALTER TABLE snapshot ADD COLUMN kind TEXT NOT NULL DEFAULT 'zip'"
            )
        db.execute("""CREATE TABLE IF NOT EXISTS stdout_cursor (
            id INTEGER PRIMARY KEY, cursor TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS service_phase (
            id INTEGER PRIMARY KEY, position TEXT NOT NULL, phase TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS snapshot_task (
            server_dir TEXT NOT NULL, filename TEXT NOT NULL,
            display_name TEXT NOT NULL,
            PRIMARY KEY (server_dir, filename))""")
        db.execute("""CREATE TABLE IF NOT EXISTS snapshot_stream (
            server_dir TEXT PRIMARY KEY, cursor TEXT NOT NULL,
            starts TEXT NOT NULL, files TEXT NOT NULL)""")
        if "running" in {
            r["name"] for r in db.execute("PRAGMA table_info(snapshot_stream)")
        }:
            db.execute("ALTER TABLE snapshot_stream RENAME COLUMN running TO starts")
            # 旧计数没有开始时间，升级时保留一个完整的保护窗口。
            now = db.execute("SELECT unixepoch()").fetchone()[0]
            for row in db.execute("SELECT * FROM snapshot_stream").fetchall():
                db.execute(
                    "UPDATE snapshot_stream SET starts=?, files=? WHERE server_dir=?",
                    (
                        json.dumps([[None, now]] * int(row["starts"])),
                        json.dumps(dict.fromkeys(json.loads(row["files"]), now)),
                        row["server_dir"],
                    ),
                )
        if "display_name" not in snapshot_columns:
            db.execute("ALTER TABLE snapshot ADD COLUMN display_name TEXT")
        if "description" not in snapshot_columns:
            db.execute("ALTER TABLE snapshot ADD COLUMN description TEXT")
        pending_columns = {
            r["name"] for r in db.execute("PRAGMA table_info(snapshot_task)")
        }
        if "id" not in pending_columns:
            db.execute("ALTER TABLE snapshot_task ADD COLUMN id TEXT")
            db.execute("ALTER TABLE snapshot_task ADD COLUMN submitted INTEGER")
            db.execute(
                "ALTER TABLE snapshot_task ADD COLUMN state TEXT DEFAULT 'creating'"
            )
            for row in db.execute("SELECT rowid FROM snapshot_task").fetchall():
                db.execute(
                    "UPDATE snapshot_task SET id=?, submitted=unixepoch() "
                    "WHERE rowid=?",
                    (str(uuid4()), row["rowid"]),
                )
        if "waiting" in {
            r["name"] for r in db.execute("PRAGMA table_info(snapshot_stream)")
        }:
            db.execute("ALTER TABLE snapshot_stream DROP COLUMN waiting")
        if "description" not in pending_columns:
            db.execute("ALTER TABLE snapshot_task ADD COLUMN description TEXT")
        for table, columns in (
            ("snapshot", snapshot_columns),
            ("snapshot_task", pending_columns),
        ):
            if "tags" not in columns:
                db.execute(
                    f"ALTER TABLE {table} ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'"
                )
        operation_columns = {
            r["name"] for r in db.execute("PRAGMA table_info(snapshot_restore)")
        }
        if "backup_id" in operation_columns:
            db.execute(
                "ALTER TABLE snapshot_restore RENAME COLUMN backup_id TO snapshot_id"
            )
        db.execute("""UPDATE snapshot_restore SET state='compensating'
                      WHERE state='rolling_back'""")
        if "restart_after" not in operation_columns:
            db.execute(
                "ALTER TABLE snapshot_restore ADD COLUMN restart_after "
                "INTEGER NOT NULL DEFAULT 0"
            )

        if "startup_id" not in operation_columns:
            db.execute("ALTER TABLE snapshot_restore ADD COLUMN startup_id TEXT")
        db.execute("DROP TRIGGER IF EXISTS restore_event")
        db.execute("""CREATE TRIGGER restore_event
            AFTER UPDATE OF state ON snapshot_restore
            WHEN NEW.state != OLD.state AND NEW.state IN
              ('succeeded','failed','recovery_required','succeeded_start_failed','succeeded_start_timeout')
            BEGIN
              INSERT INTO event(type,resource_id,payload)
              VALUES (CASE WHEN NEW.state='succeeded' THEN 'gtnh.snapshot.restored'
                           ELSE 'gtnh.snapshot.restore_failed' END,
                      NEW.id,json_object('snapshot_id',NEW.snapshot_id,'state',NEW.state,
                        'late_start',OLD.state='succeeded_start_timeout'
                        AND NEW.state='succeeded'));
            END""")


def unsafe_restore(workspace: Path) -> bool:
    if not (workspace / "data.db").exists():
        return False
    with database(workspace) as db:
        row = db.execute(
            """SELECT 1 FROM snapshot_restore
               WHERE state IN ('switching', 'compensating', 'recovery_required')"""
        ).fetchone()
        return row is not None


def active_operation(workspace: Path):
    if not (workspace / "data.db").exists():
        return None
    with database(workspace) as db:
        return db.execute(
            """SELECT id, state FROM snapshot_restore
               WHERE state IN (
                 'preparing', 'extracting', 'stopping_service',
                 'switching', 'compensating', 'starting_service'
               )
               ORDER BY rowid DESC LIMIT 1"""
        ).fetchone()


def mark_interrupted(workspace: Path):
    """仅在持有独占锁时调用，其他 worker 的活跃任务不会被误判为中断。"""
    with database(workspace) as db:
        db.execute("""
            UPDATE snapshot_restore SET state='failed', error='任务中断，原存档未修改'
            WHERE state IN ('preparing', 'extracting')
        """)
        db.execute("""
            UPDATE snapshot_restore SET state='recovery_required',
                error='切换中断，请人工核对存档'
            WHERE state IN ('switching', 'compensating')
        """)
        db.execute("""
            UPDATE snapshot_restore SET state='failed',
                error='停服中断，存档未切换'
            WHERE state='stopping_service'
        """)
        db.execute("""
            UPDATE snapshot_restore SET
                state=CASE WHEN startup_id IS NULL THEN 'succeeded_start_failed'
                    ELSE 'succeeded_start_timeout' END,
                error='存档已恢复，服务启动中断，未确认就绪'
            WHERE state='starting_service'
        """)


def record_step(workspace: Path, operation_id: str, state: str, step=0, error=None):
    with database(workspace) as db:
        result = db.execute(
            "UPDATE snapshot_restore SET state=?, step=?, error=? WHERE id=?",
            (state, step, error, operation_id),
        )
        if result.rowcount != 1:
            raise sqlite3.DatabaseError("恢复任务记录缺失")


def default_name(row):
    if row["kind"] == "directory":
        return f"checkpoint-{row['target_id'][:8]}"
    return row["filename"].removesuffix(".zip")


def snapshot_names(db, server, exclude=None):
    """当前有效索引及创建中预留的名称。调用方持有写事务。"""
    rows = db.execute(
        """SELECT s.id,s.kind,s.filename,s.display_name,h.snapshot_id AS target_id
        FROM snapshot s LEFT JOIN snapshot_restore h ON h.id=s.id
        WHERE s.status!='missing' AND (s.kind='zip' OR (h.server_dir=? AND h.expired=0))
        UNION ALL
        SELECT id,'zip',filename,display_name,NULL FROM snapshot_task
        WHERE server_dir=? AND state='creating'""",
        (str(server), str(server)),
    )
    return {
        row["display_name"] or default_name(row) for row in rows if row["id"] != exclude
    }


def index_point(db, op, key, size, timestamp):
    restore = db.execute(
        "SELECT server_dir,snapshot_id FROM snapshot_restore WHERE id=?", (op,)
    ).fetchone()
    base = f"checkpoint-{restore['snapshot_id'][:8]}"
    names = snapshot_names(db, restore["server_dir"], exclude=op)
    name = base
    suffix = 2
    while name in names:
        name = f"{base}-{suffix}"
        suffix += 1
    db.execute(
        """INSERT INTO snapshot
        (id,filename,identity,size,mtime_ns,status,kind,display_name)
        VALUES (?,?,?,?,?,'ready','directory',?) ON CONFLICT(id) DO NOTHING""",
        (op, "before-" + op, key, size, timestamp, name if name != base else None),
    )


def expire_points(db, server_dir, limit):
    db.execute(
        """UPDATE snapshot_restore SET expired=1 WHERE id IN (
             SELECT id FROM snapshot_restore WHERE server_dir=? AND expired=0
             AND snapshot_key IS NOT NULL ORDER BY rowid DESC LIMIT -1 OFFSET ?)""",
        (server_dir, min(limit, 2**63 - 1)),
    )
    db.execute("""UPDATE snapshot SET status='missing' WHERE kind='directory'
        AND id IN (SELECT id FROM snapshot_restore WHERE expired=1)""")
