"""GTNH 本地 SQLite 数据库。每次事务独立连接，不跨线程共享。"""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


@contextmanager
def database(workspace: Path):
    with closing(sqlite3.connect(workspace / "data.db", timeout=2)) as db, db:
        db.row_factory = sqlite3.Row
        yield db


def init_database(workspace: Path):
    with database(workspace) as db:
        db.execute("BEGIN IMMEDIATE")
        tables = {
            r["name"]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for old, new in (
            ("backups", "snapshot"),
            ("backup", "snapshot"),
            ("restore_operations", "backup_history"),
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
            CREATE TABLE IF NOT EXISTS backup_history (
                id TEXT PRIMARY KEY,
                server_dir TEXT NOT NULL,
                backup_id TEXT NOT NULL,
                source_id TEXT,
                state TEXT NOT NULL,
                step INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                restart_after INTEGER NOT NULL DEFAULT 0
            );
        """)
        if "created_at" not in {
            r["name"] for r in db.execute("PRAGMA table_info(backup_history)")
        }:
            db.execute("ALTER TABLE backup_history ADD COLUMN created_at TEXT")
            db.execute("ALTER TABLE backup_history ADD COLUMN snapshot_key TEXT")
            db.execute(
                "ALTER TABLE backup_history ADD COLUMN expired "
                "INTEGER NOT NULL DEFAULT 0"
            )
        backup_columns = {r["name"] for r in db.execute("PRAGMA table_info(snapshot)")}
        if "kind" not in backup_columns:
            db.execute(
                "ALTER TABLE snapshot ADD COLUMN kind TEXT NOT NULL DEFAULT 'zip'"
            )
        db.execute("""CREATE TABLE IF NOT EXISTS stdout_cursor (
            id INTEGER PRIMARY KEY, cursor TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS service_phase (
            id INTEGER PRIMARY KEY, position TEXT NOT NULL, phase TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS backup_stream (
            server_dir TEXT PRIMARY KEY, cursor TEXT NOT NULL, waiting INTEGER NOT NULL,
            running INTEGER NOT NULL, files TEXT NOT NULL)""")
        if "display_name" not in backup_columns:
            db.execute("ALTER TABLE snapshot ADD COLUMN display_name TEXT")
        if "description" not in backup_columns:
            db.execute("ALTER TABLE snapshot ADD COLUMN description TEXT")
        operation_columns = {
            r["name"] for r in db.execute("PRAGMA table_info(backup_history)")
        }
        if "restart_after" not in operation_columns:
            db.execute(
                "ALTER TABLE backup_history ADD COLUMN restart_after "
                "INTEGER NOT NULL DEFAULT 0"
            )


def unsafe_restore(workspace: Path) -> bool:
    if not (workspace / "data.db").exists():
        return False
    with database(workspace) as db:
        row = db.execute(
            """SELECT 1 FROM backup_history
               WHERE state IN ('switching', 'rolling_back', 'recovery_required')"""
        ).fetchone()
        return row is not None


def active_operation(workspace: Path):
    if not (workspace / "data.db").exists():
        return None
    with database(workspace) as db:
        return db.execute(
            """SELECT id, source_id, state FROM backup_history
               WHERE state IN (
                 'preparing', 'extracting', 'stopping_service',
                 'switching', 'rolling_back', 'starting_service'
               )
               ORDER BY rowid DESC LIMIT 1"""
        ).fetchone()


def mark_interrupted(workspace: Path):
    """仅在持有独占锁时调用，其他 worker 的活跃任务不会被误判为中断。"""
    with database(workspace) as db:
        db.execute("""
            UPDATE backup_history SET state='failed', error='任务中断，原存档未修改'
            WHERE state IN ('preparing', 'extracting')
        """)
        db.execute("""
            UPDATE backup_history SET state='recovery_required',
                error='切换中断，请人工核对存档'
            WHERE state IN ('switching', 'rolling_back')
        """)
        db.execute("""
            UPDATE backup_history SET state='failed',
                error='停服中断，存档未切换'
            WHERE state='stopping_service'
        """)
        db.execute("""
            UPDATE backup_history SET
                state=CASE WHEN source_id IS NULL
                  THEN 'succeeded_start_failed'
                  ELSE 'rolled_back_start_failed' END,
                error='存档切换完成，但服务启动中断'
            WHERE state='starting_service'
        """)


def record_step(workspace: Path, operation_id: str, state: str, step=0, error=None):
    with database(workspace) as db:
        result = db.execute(
            "UPDATE backup_history SET state=?, step=?, error=? WHERE id=?",
            (state, step, error, operation_id),
        )
        if result.rowcount != 1:
            raise sqlite3.DatabaseError("恢复任务记录缺失")


def index_point(db, op, key, size, timestamp):
    db.execute(
        """INSERT INTO snapshot
        (id,filename,identity,size,mtime_ns,status,kind)
        VALUES (?,?,?,?,?,'ready','directory') ON CONFLICT(id) DO NOTHING""",
        (op, "before-" + op, key, size, timestamp),
    )


def expire_points(db, server_dir, limit):
    db.execute(
        """UPDATE backup_history SET expired=1 WHERE id IN (
             SELECT id FROM backup_history WHERE server_dir=? AND expired=0
             AND snapshot_key IS NOT NULL ORDER BY rowid DESC LIMIT -1 OFFSET ?)""",
        (server_dir, min(limit, 2**63 - 1)),
    )
    db.execute("""UPDATE snapshot SET status='missing' WHERE kind='directory'
        AND id IN (SELECT id FROM backup_history WHERE expired=1)""")
