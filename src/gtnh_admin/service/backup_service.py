"""GTNH 备份文件管理与可撤销的停服恢复。"""

import errno
import os
import shutil
import sqlite3
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import gevent
import portalocker

from gtnh_admin import model
from gtnh_admin.service.backup_files import (
    ROOTS,
    BackupConflict,
    BackupError,
    BackupNotFound,
    BackupStorageError,
    backup_file,
    extract,
    require_directory,
    scan,
)
from gtnh_admin.service.control_service import GTNHControl
from gtnh_admin.service.maintenance import maintenance_lock
from utils.log import log


class BackupNotConfigured(BackupError):
    """未配置备份目录。"""


@contextmanager
def _storage():
    try:
        yield
    except portalocker.exceptions.AlreadyLocked as ex:
        raise BackupConflict("服务正在启停或存档正在维护，请稍后再试") from ex
    except (OSError, sqlite3.Error, portalocker.LockException) as ex:
        raise BackupStorageError("备份存储不可用，请检查目录、权限和磁盘空间") from ex


def _file_io(func, *args):
    # gevent 会把线程中未捕获的异常和本地路径直接打印到 stderr。
    def run():
        try:
            return func(*args)
        except (OSError, sqlite3.Error, BackupError) as ex:
            return ex

    result = gevent.get_hub().threadpool.apply(run)
    if isinstance(result, Exception):
        raise result
    return result


def _move(src, dst):
    require_directory(src)
    if os.path.lexists(dst):
        raise BackupConflict("目标目录已存在，已中止切换")
    try:
        src.rename(dst)
    except OSError as ex:
        if ex.errno == errno.EXDEV:
            raise BackupStorageError("存档与恢复工作区需要位于同一挂载") from ex
        raise


class GTNHBackupService:
    def __init__(self, control: GTNHControl, server_dir: str, workspace: Path):
        self.control = control
        self.workspace = workspace
        self.root = workspace / "backup"
        self.server = Path(server_dir) if server_dir else None
        self.task = None
        if self.server:
            model.init_database(workspace)
            self._check_interrupted()

    def _check_interrupted(self):
        try:
            with maintenance_lock(self.workspace):
                model.mark_interrupted(self.workspace)
        except portalocker.exceptions.AlreadyLocked:
            pass  # 其他 worker 正在执行，不抢占任务。

    def _configured(self):
        if self.server is None:
            raise BackupNotConfigured("尚未配置 GTNH 备份目录")

    def _index_lock(self):
        return portalocker.Lock(
            self.workspace / "backup-index.lock", mode="a", timeout=0
        )

    def list_backups(self):
        self._configured()
        with _storage(), self._index_lock():
            require_directory(self.server)
            rows = _file_io(scan, self.workspace, self.server)
        backups = [
            {
                "id": row["id"],
                "filename": row["filename"],
                "size": row["size"],
                "created_at": datetime.fromtimestamp(
                    row["mtime_ns"] / 1e9, timezone.utc
                ),
                "status": row["status"],
            }
            for row in rows
        ]
        return {"count": len(backups), "backups": backups}

    def delete(self, backup_id):
        self._configured()
        with (
            _storage(),
            self._index_lock(),
            maintenance_lock(self.workspace, shared=True),
        ):
            require_directory(self.server)
            path, _ = backup_file(self.workspace, self.server, backup_id)
            path.unlink()
            with model.database(self.workspace) as db:
                db.execute(
                    "UPDATE backups SET status='missing' WHERE id=?", (backup_id,)
                )
        log.info("已删除备份 %s", backup_id)

    def status(self, operation_id=None):
        self._configured()
        with _storage():
            self._check_interrupted()
            with model.database(self.workspace) as db:
                point = model.rollback_point(db, str(self.server))
                row = db.execute(
                    """SELECT id, backup_id, state, source_id, error, step
                       FROM restore_operations WHERE (? IS NULL OR id=?)
                       ORDER BY rowid DESC LIMIT 1""",
                    (operation_id, operation_id),
                ).fetchone()
            if operation_id and not row:
                raise BackupNotFound("恢复任务不存在")
            return {
                "operation_id": row["id"] if row else None,
                "backup_id": row["backup_id"] if row else None,
                "state": row["state"] if row else "idle",
                "action": ("rollback" if row["source_id"] else "restore")
                if row
                else None,
                "step": row["step"] if row else 0,
                "error": row["error"] if row else None,
                "rollback_id": point["id"] if point else None,
            }

    def _check_stopped(self):
        if self.control.status()["state"] != "absent":
            raise BackupConflict("请先停止服务并等待服务移除完成")
        if any(
            p.name.startswith("start-") and p.suffix == ".pending"
            for p in self.workspace.iterdir()
        ):
            raise BackupConflict("服务启动结果未确认，暂不能切换存档")

    def restore(self, backup_id, previous_restore_id=None):
        return self._submit(backup_id, previous_restore_id)

    def rollback(self):
        return self._submit(None, None)

    def _submit(self, backup_id, previous_restore_id):
        self._configured()
        lock = maintenance_lock(self.workspace)
        with _storage():
            lock.acquire()
            try:
                model.mark_interrupted(self.workspace)
                if model.unsafe_restore(self.workspace):
                    raise BackupConflict("存档切换未确认，请先人工核对")
                require_directory(self.server)
                with model.database(self.workspace) as db:
                    point = model.rollback_point(db, str(self.server))
                source_id = None
                if backup_id is None:
                    if not point:
                        raise BackupConflict("没有可撤销的恢复操作")
                    source_id, backup_id = point["id"], point["backup_id"]
                else:
                    if previous_restore_id != (point["id"] if point else None):
                        raise BackupConflict("请核对并指定将被替代的撤销点 ID")
                    backup_file(self.workspace, self.server, backup_id)
                self._check_stopped()
                operation_id = str(uuid4())
                with model.database(self.workspace) as db:
                    db.execute(
                        """INSERT INTO restore_operations
                           (id, server_dir, backup_id, source_id, state)
                           VALUES (?, ?, ?, ?, 'preparing')""",
                        (operation_id, str(self.server), backup_id, source_id),
                    )
                self.task = gevent.spawn(
                    self._run, lock, operation_id, backup_id, source_id
                )
            except BaseException:
                lock.release()
                raise
        return {"operation_id": operation_id, "accepted": True, "in_progress": True}

    def _run(self, lock, op, backup_id, source_id):
        moved = []
        created_staging = False
        staging = self.root / "staging" / op
        saved = self.root / "rollback" / op
        try:
            for path in (self.root, staging.parent, saved.parent):
                path.mkdir(exist_ok=True)
                require_directory(path)
            require_directory(self.server)
            for name in ROOTS:
                path = self.server / name
                require_directory(path)
                if path.stat().st_dev != self.root.stat().st_dev:
                    raise BackupStorageError("存档与工作区须位于同一文件系统")
            if source_id:
                incoming = saved.parent / str(UUID(source_id))
                require_directory(incoming)
            else:
                incoming = staging
                staging.mkdir()
                created_staging = True
                model.record_step(self.workspace, op, "extracting")
                path, identity = backup_file(self.workspace, self.server, backup_id)
                _file_io(extract, path, identity, staging)
                backup_file(self.workspace, self.server, backup_id)
            for name in ROOTS:
                require_directory(incoming / name)
            saved.mkdir()
            self._check_stopped()
            state = "rolling_back" if source_id else "switching"
            model.record_step(self.workspace, op, state)
            for src, dst in ((self.server, saved), (incoming, self.server)):
                for name in ROOTS:
                    _move(src / name, dst / name)
                    moved.append((src / name, dst / name))
                    model.record_step(self.workspace, op, state, len(moved))
            model.record_step(
                self.workspace, op, "rolled_back" if source_id else "succeeded", 4
            )
        except Exception as ex:
            self._compensate(op, moved, ex)
        else:
            log.info("存档切换完成 %s", op)
            with suppress(OSError):
                incoming.rmdir()
        finally:
            lock.release()
            if created_staging and not moved:
                _file_io(shutil.rmtree, staging, True)
            if not moved:
                with suppress(OSError):
                    saved.rmdir()

    def _compensate(self, op, moved, error):
        log.error("存档任务 %s 失败 %s", op, type(error).__name__)
        try:
            while moved:
                src, dst = moved[-1]
                _move(dst, src)
                moved.pop()
                model.record_step(self.workspace, op, "rolling_back", len(moved))
        except (BackupError, OSError, sqlite3.Error):
            log.error("存档任务 %s 回退未完成，请人工核对", op)
            model.record_step(
                self.workspace,
                op,
                "recovery_required",
                len(moved),
                "回退未完成，请人工核对存档",
            )
            return
        reason = (
            str(error)
            if isinstance(error, BackupError)
            else "恢复失败，原存档未修改或已还原"
        )
        model.record_step(self.workspace, op, "failed", error=reason)
