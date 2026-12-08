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
        db.executescript("""
            CREATE TABLE IF NOT EXISTS backups (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL UNIQUE,
                identity TEXT NOT NULL,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS restore_operations (
                id TEXT PRIMARY KEY,
                server_dir TEXT NOT NULL,
                backup_id TEXT NOT NULL,
                source_id TEXT,
                state TEXT NOT NULL,
                step INTEGER NOT NULL DEFAULT 0,
                error TEXT
            );
        """)


def unsafe_restore(workspace: Path) -> bool:
    if not (workspace / "data.db").exists():
        return False
    with database(workspace) as db:
        row = db.execute(
            """SELECT 1 FROM restore_operations
               WHERE state IN ('switching', 'rolling_back', 'recovery_required')"""
        ).fetchone()
        return row is not None


def mark_interrupted(workspace: Path):
    """仅在持有独占锁时调用，其他 worker 的活跃任务不会被误判为中断。"""
    with database(workspace) as db:
        db.execute("""
            UPDATE restore_operations SET state='failed', error='任务中断，原存档未修改'
            WHERE state IN ('preparing', 'extracting')
        """)
        db.execute("""
            UPDATE restore_operations SET state='recovery_required',
                error='切换中断，请人工核对存档'
            WHERE state IN ('switching', 'rolling_back')
        """)


def record_step(workspace: Path, operation_id: str, state: str, step=0, error=None):
    with database(workspace) as db:
        result = db.execute(
            "UPDATE restore_operations SET state=?, step=?, error=? WHERE id=?",
            (state, step, error, operation_id),
        )
        if result.rowcount != 1:
            raise sqlite3.DatabaseError("恢复任务记录缺失")


def rollback_point(db, server_dir: str):
    last = db.execute(
        """SELECT id, backup_id, state FROM restore_operations
           WHERE server_dir=? AND state IN ('succeeded','rolled_back')
           ORDER BY rowid DESC LIMIT 1""",
        (server_dir,),
    ).fetchone()
    return last if last and last["state"] == "succeeded" else None
