"""GTNH 备份文件管理与保持服务终态的恢复。"""

import errno
import os
import shutil
import sqlite3
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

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
from gtnh_admin.service.backup_points import (
    copy_snapshot,
    delete_snapshot,
    snapshot_key,
    snapshot_path,
)
from gtnh_admin.service.control_service import GTNHControl
from gtnh_admin.service.maintenance import has_pending_start, maintenance_lock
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


def point_info(path):
    size = sum(
        f.stat().st_size for f in path.rglob("*") if not f.is_symlink() and f.is_file()
    )
    return size, path.stat().st_mtime_ns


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
    def __init__(
        self,
        control: GTNHControl,
        server_dir: str,
        workspace: Path,
        max_rollback_points: int,
    ):
        self.control = control
        self.monitor = None
        self.workspace = workspace
        self.root = workspace / "backup"
        self.server = Path(server_dir) if server_dir else None
        self.task = None
        self.max_rollback_points = max_rollback_points
        if self.server or (workspace / "data.db").exists():
            model.init_database(workspace)
        if self.server:
            self._check_interrupted(startup=True)

    def _check_interrupted(self, startup=False):
        try:
            with maintenance_lock(self.workspace):
                model.mark_interrupted(self.workspace)
                if startup and not model.unsafe_restore(self.workspace):
                    self._prepare_history()
        except portalocker.exceptions.AlreadyLocked:
            pass  # 其他 worker 正在执行，不抢占任务。

    def _configured(self):
        if self.server is None:
            raise BackupNotConfigured("尚未配置 GTNH 备份目录")

    def _index_lock(self):
        return portalocker.Lock(
            self.workspace / "backup-index.lock", mode="a", timeout=0
        )

    @staticmethod
    def _backup_item(row):
        return {
            "id": row["id"],
            "filename": row["filename"],
            "display_name": row["display_name"] or row["filename"],
            "description": row["description"],
            "size": row["size"],
            "created_at": datetime.fromtimestamp(row["mtime_ns"] / 1e9, timezone.utc),
            "status": row["status"],
        }

    def list_backups(self):
        self._configured()
        with _storage(), self._index_lock():
            require_directory(self.server)
            rows = _file_io(scan, self.workspace, self.server)
        backups = [self._backup_item(row) for row in rows]
        return {"count": len(backups), "backups": backups}

    def list_snapshots(self):
        items = [dict(item, kind="zip") for item in self.list_backups()["backups"]]
        with _storage(), model.database(self.workspace) as db:
            rows = db.execute(
                """SELECT s.*, h.snapshot_key, h.expired FROM snapshot s
                JOIN backup_history h ON h.id=s.id
                WHERE h.server_dir=? AND s.kind='directory'
                AND s.status='ready' AND h.expired=0""",
                (str(self.server),),
            ).fetchall()
            for row in rows:
                if self._snapshot_available(row):
                    items.append(dict(self._backup_item(row), kind="directory"))
        items.sort(key=lambda item: item["created_at"], reverse=True)
        return {"count": len(items), "snapshots": items}

    def update_metadata(self, backup_id, changes):
        self._configured()
        with _storage(), self._index_lock():
            require_directory(self.server)
            _file_io(scan, self.workspace, self.server)
            with model.database(self.workspace) as db:
                row = db.execute(
                    "SELECT * FROM snapshot WHERE id=?", (backup_id,)
                ).fetchone()
                if row and row["kind"] == "directory":
                    point = db.execute(
                        "SELECT * FROM backup_history WHERE id=? AND server_dir=?",
                        (backup_id, str(self.server)),
                    ).fetchone()
                    if not self._snapshot_available(point):
                        raise BackupNotFound("快照不存在")
                if not row or row["status"] == "missing":
                    raise BackupNotFound("备份不存在，请刷新列表")
                columns = [
                    name for name in ("display_name", "description") if name in changes
                ]
                db.execute(
                    f"UPDATE snapshot SET {', '.join(f'{name}=?' for name in columns)} "
                    "WHERE id=?",
                    (*(changes[name] for name in columns), backup_id),
                )
                row = db.execute(
                    "SELECT * FROM snapshot WHERE id=?", (backup_id,)
                ).fetchone()
        return self._backup_item(row)

    def delete(self, backup_id):
        self._configured()
        with (
            _storage(),
            maintenance_lock(self.workspace, shared=True),
        ):
            require_directory(self.server)
            if self.monitor:
                self.monitor.guard()
            with self._index_lock():
                self._delete_locked(backup_id)
        log.info("已删除快照 %s", backup_id)

    def _delete_locked(self, backup_id):
        with model.database(self.workspace) as db:
            point = db.execute(
                """SELECT h.* FROM backup_history h JOIN snapshot s ON s.id=h.id
                    WHERE h.server_dir=? AND h.id=? AND s.kind='directory'""",
                (str(self.server), backup_id),
            ).fetchone()
        if point:
            if not self._snapshot_available(point):
                raise BackupNotFound("快照不存在")
            path = snapshot_path(self.root, backup_id)
            if self.server.resolve().is_relative_to(path.resolve()):
                raise BackupConflict("游戏目录位于快照内")
            _file_io(delete_snapshot, path, point["snapshot_key"])
        else:
            path, _ = backup_file(self.workspace, self.server, backup_id)
            path.unlink()
        with model.database(self.workspace) as db:
            if point:
                db.execute(
                    "UPDATE backup_history SET expired=1, snapshot_key=NULL WHERE id=?",
                    (backup_id,),
                )
            db.execute("UPDATE snapshot SET status='missing' WHERE id=?", (backup_id,))

    def _snapshot_available(self, row):
        if not row or row["expired"] or not row["snapshot_key"]:
            return False
        try:
            return (
                snapshot_key(snapshot_path(self.root, row["id"])) == row["snapshot_key"]
            )
        except (OSError, BackupError):
            return False

    def _prepare_history(self):
        with model.database(self.workspace) as db:
            # 旧版本会在成功撤销时移走来源目录，不能重新认领该点。
            legacy = db.execute(
                """SELECT id FROM backup_history WHERE server_dir=?
                   AND created_at IS NULL AND expired=0 AND snapshot_key IS NULL
                   AND state IN ('succeeded','rolled_back')
                   AND id NOT IN (SELECT source_id FROM backup_history
                     WHERE state='rolled_back' AND source_id IS NOT NULL
                     AND created_at IS NULL)""",
                (str(self.server),),
            ).fetchall()
            for row in legacy:
                try:
                    key = snapshot_key(snapshot_path(self.root, row["id"]))
                except (BackupError, OSError):
                    continue
                db.execute(
                    "UPDATE backup_history SET snapshot_key=? WHERE id=?",
                    (key, row["id"]),
                )
            model.expire_points(db, str(self.server), self.max_rollback_points)
        self._clean_expired()

        with model.database(self.workspace) as db:
            rows = db.execute(
                """SELECT * FROM backup_history WHERE server_dir=? AND expired=0
              AND snapshot_key IS NOT NULL AND id NOT IN (SELECT id FROM snapshot)""",
                (str(self.server),),
            ).fetchall()
        for row in rows:
            if self._snapshot_available(row):
                self._index_point(
                    row["id"], snapshot_path(self.root, row["id"]), row["snapshot_key"]
                )

    def _index_point(self, op, path, key):
        size, stamp = _file_io(point_info, path)
        with model.database(self.workspace) as db:
            model.index_point(db, op, key, size, stamp)

    def _clean_expired(self):
        with model.database(self.workspace) as db:
            rows = db.execute(
                """SELECT id, snapshot_key FROM backup_history WHERE server_dir=?
                   AND expired=1 AND snapshot_key IS NOT NULL
                   AND state IN (
                     'succeeded', 'rolled_back',
                     'succeeded_start_failed', 'rolled_back_start_failed'
                   )""",
                (str(self.server),),
            ).fetchall()
        for row in rows:
            try:
                path = snapshot_path(self.root, row["id"])
                if self.server.resolve().is_relative_to(path.resolve()):
                    raise BackupConflict("游戏目录位于回滚点内")
                if os.path.lexists(path):
                    _file_io(delete_snapshot, path, row["snapshot_key"])
                with model.database(self.workspace) as db:
                    db.execute(
                        "UPDATE backup_history SET snapshot_key=NULL WHERE id=?",
                        (row["id"],),
                    )
            except (BackupError, OSError, sqlite3.Error):
                log.warning("过期回滚点 %s 清理未完成，请核对目录", row["id"])

    def _operation(self, row):
        return {
            "operation_id": row["id"] if row else None,
            "backup_id": row["backup_id"] if row else None,
            "state": row["state"] if row else "idle",
            "action": ("rollback" if row["source_id"] else "restore") if row else None,
            "step": row["step"] if row else 0,
            "error": row["error"] if row else None,
            "source_operation_id": row["source_id"] if row else None,
            "created_at": row["created_at"] if row else None,
            "restart_after": bool(row["restart_after"]) if row else False,
            "can_rollback": self._snapshot_available(row),
        }

    def history(self):
        self._configured()
        with _storage():
            self._check_interrupted()
            with model.database(self.workspace) as db:
                rows = db.execute(
                    """SELECT * FROM backup_history WHERE server_dir=?
                       ORDER BY rowid DESC""",
                    (str(self.server),),
                ).fetchall()
            return {"operations": [self._operation(row) for row in rows]}

    def status(self, operation_id=None):
        self._configured()
        with _storage():
            self._check_interrupted()
            with model.database(self.workspace) as db:
                row = db.execute(
                    """SELECT * FROM backup_history WHERE server_dir=?
                       AND (? IS NULL OR id=?) ORDER BY rowid DESC LIMIT 1""",
                    (str(self.server), operation_id, operation_id),
                ).fetchone()
            if operation_id and not row:
                raise BackupNotFound("恢复任务不存在")
            return self._operation(row)

    def _check_pending_start(self):
        if has_pending_start(self.workspace):
            raise BackupConflict("服务启动结果未确认，暂不能切换存档")

    def _service_restart_after(self):
        self._check_pending_start()
        state = self.control.maintenance_service_state()
        if state not in ("started", "stopped"):
            raise BackupConflict("服务正在启动、停止或重启，暂不能切换存档")
        return state == "started"

    def _check_stopped(self):
        self._check_pending_start()
        if self.control.maintenance_service_state() != "stopped":
            raise BackupConflict("请先停止服务并等待服务停止完成")

    def restore(self, backup_id):
        self._configured()
        lock = maintenance_lock(self.workspace)
        with _storage():
            lock.acquire()
            try:
                if self.monitor:
                    self.monitor.guard()
                model.mark_interrupted(self.workspace)
                if model.unsafe_restore(self.workspace):
                    raise BackupConflict("存档切换未确认，请先人工核对")
                require_directory(self.server)
                self._prepare_history()
                key = None
                with model.database(self.workspace) as db:
                    directory = db.execute(
                        "SELECT id FROM snapshot WHERE kind='directory' AND id=?",
                        (backup_id,),
                    ).fetchone()
                source_id = backup_id if directory else None
                if source_id is not None:
                    with model.database(self.workspace) as db:
                        point = db.execute(
                            """SELECT * FROM backup_history
                               WHERE server_dir=? AND id=?""",
                            (str(self.server), source_id),
                        ).fetchone()
                    if not point:
                        raise BackupNotFound("指定操作不存在")
                    if not self._snapshot_available(point):
                        raise BackupConflict("该操作的回滚点不可用")
                    key = point["snapshot_key"]
                else:
                    backup_file(self.workspace, self.server, backup_id)
                restart_after = self._service_restart_after()
                operation_id = str(uuid4())
                with model.database(self.workspace) as db:
                    db.execute(
                        """INSERT INTO backup_history
                           (id, server_dir, backup_id, source_id, state,
                            created_at, restart_after)
                           VALUES (?, ?, ?, ?, 'preparing', ?, ?)""",
                        (
                            operation_id,
                            str(self.server),
                            backup_id,
                            None,
                            datetime.now(timezone.utc).isoformat(),
                            int(restart_after),
                        ),
                    )
                self.task = gevent.spawn(
                    self._run,
                    lock,
                    operation_id,
                    backup_id,
                    source_id,
                    key,
                    restart_after,
                )
            except BaseException:
                lock.release()
                raise
        return {"operation_id": operation_id, "accepted": True, "in_progress": True}

    def _run(self, lock, op, backup_id, source_id, key, restart_after):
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
            staging.mkdir()
            created_staging = True
            if source_id:
                _file_io(
                    copy_snapshot, snapshot_path(self.root, source_id), key, staging
                )
            else:
                model.record_step(self.workspace, op, "extracting")
                path, identity = backup_file(self.workspace, self.server, backup_id)
                _file_io(extract, path, identity, staging)
                backup_file(self.workspace, self.server, backup_id)
            for name in ROOTS:
                require_directory(staging / name)
            saved.mkdir()
            if restart_after:
                model.record_step(self.workspace, op, "stopping_service")
                self.control.stop_for_maintenance()
            self._check_stopped()
            state = "switching"
            model.record_step(self.workspace, op, state)
            for src, dst in ((self.server, saved), (staging, self.server)):
                for name in ROOTS:
                    _move(src / name, dst / name)
                    moved.append((src / name, dst / name))
                    model.record_step(self.workspace, op, state, len(moved))
            key = snapshot_key(saved)
            size, stamp = _file_io(point_info, saved)
            with model.database(self.workspace) as db:
                model.index_point(db, op, key, size, stamp)
                result_state = "starting_service" if restart_after else "succeeded"
                result = db.execute(
                    """UPDATE backup_history SET state=?, step=4, snapshot_key=?
                       WHERE id=?""",
                    (
                        result_state,
                        key,
                        op,
                    ),
                )
                if result.rowcount != 1:
                    raise sqlite3.DatabaseError("恢复任务记录缺失")
                model.expire_points(db, str(self.server), self.max_rollback_points)
        except Exception as ex:
            self._compensate(op, moved, ex)
        else:
            if restart_after:
                try:
                    self.control.start_for_maintenance()
                except Exception as ex:
                    failed_state = "succeeded_start_failed"
                    model.record_step(
                        self.workspace,
                        op,
                        failed_state,
                        4,
                        "存档切换完成，但服务启动失败",
                    )
                    log.error(
                        "存档任务 %s 已切换但服务启动失败 %s",
                        op,
                        type(ex).__name__,
                    )
                else:
                    model.record_step(
                        self.workspace,
                        op,
                        "succeeded",
                        4,
                    )
            log.info("存档切换完成 %s", op)
            with suppress(OSError):
                staging.rmdir()
            self._clean_expired()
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
