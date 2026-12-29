"""GTNH 快照文件管理与保持服务终态的恢复。"""

import errno
import json
import os
import re
import shutil
import sqlite3
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import gevent
import portalocker
from gevent.event import Event

import model
from service.control_service import GTNHControl
from service.maintenance import has_pending_start, maintenance_lock
from service.snapshot_files import (
    ROOTS,
    SnapshotConflict,
    SnapshotError,
    SnapshotNotFound,
    SnapshotStorageError,
    extract,
    require_directory,
    scan,
    snapshot_file,
)
from service.snapshot_points import (
    check_tree,
    copy_snapshot,
    delete_snapshot,
    reject_mounts,
    snapshot_key,
    snapshot_path,
)
from utils.log import log


class SnapshotNotConfigured(SnapshotError):
    """未配置快照目录。"""


@contextmanager
def _storage():
    try:
        yield
    except portalocker.exceptions.AlreadyLocked as ex:
        raise SnapshotConflict("服务正在启停或存档正在维护，请稍后再试") from ex
    except (OSError, sqlite3.Error, portalocker.LockException) as ex:
        raise SnapshotStorageError("快照存储不可用，请检查目录、权限和磁盘空间") from ex


def _file_io(func, *args):
    # gevent 会把线程中未捕获的异常和本地路径直接打印到 stderr。
    def run():
        try:
            return func(*args)
        except (OSError, sqlite3.Error, SnapshotError) as ex:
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
        raise SnapshotConflict("目标目录已存在，已中止切换")
    try:
        src.rename(dst)
    except OSError as ex:
        if ex.errno == errno.EXDEV:
            raise SnapshotStorageError("存档与恢复工作区需要位于同一挂载") from ex
        raise


class GTNHSnapshotService:
    def __init__(
        self,
        control: GTNHControl,
        server_dir: str,
        workspace: Path,
        max_pre_restore: int,
    ):
        self.control = control
        self.monitor = None
        self.create_timeout = 600
        self.startup_timeout = 600
        self.start_waiter = None
        self.start_requested = Event()
        self.workspace = workspace
        self.server = Path(server_dir) if server_dir else None
        self.root = self.server / ".gtnh-admin" if self.server else None
        self.legacy_root = workspace / "snapshot"
        self.task = None
        self.max_pre_restore = max_pre_restore
        model.init_database(workspace)
        if self.server:
            self._check_interrupted(startup=True)

    def _check_interrupted(self, startup=False):
        try:
            with maintenance_lock(self.workspace):
                model.mark_interrupted(self.workspace)
                if startup and not model.unsafe_restore(self.workspace):
                    self._migrate_storage()
                    self._prepare_directories()
        except portalocker.exceptions.AlreadyLocked:
            pass  # 其他 worker 正在执行，不抢占任务。

    def _migrate_storage(self):
        legacy = self.legacy_root
        backup = self.workspace / "backup"
        if os.path.lexists(backup):
            require_directory(backup)
            if os.path.lexists(legacy) or os.path.lexists(self.root):
                raise SnapshotStorageError("新旧快照目录同时存在，请人工核对")
            backup.rename(legacy)
        if os.path.lexists(legacy):
            require_directory(legacy)
            rollback = legacy / "rollback"
            if os.path.lexists(rollback):
                require_directory(rollback)
                if os.path.lexists(legacy / "directories"):
                    raise SnapshotStorageError("新旧快照目录同时存在，请人工核对")
                rollback.rename(legacy / "directories")

    def _point_path(self, operation_id):
        require_directory(self.server)
        return snapshot_path(self.root, self.legacy_root, operation_id)

    def _configured(self):
        if self.server is None:
            raise SnapshotNotConfigured("尚未配置 GTNH 快照目录")

    def _index_lock(self):
        return portalocker.Lock(
            self.workspace / "snapshot-index.lock", mode="a", timeout=0
        )

    @staticmethod
    def _snapshot_item(row):
        if row["kind"] == "directory":
            source = "checkpoint"
        elif re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}){5}\.zip", row["filename"]):
            source = "auto"
        else:
            source = "manual"
        return {
            "source": source,
            "tags": json.loads(row["tags"]),
            "id": row["id"],
            "kind": row["kind"],
            "filename": row["filename"],
            "display_name": row["display_name"] or model.default_name(row),
            "description": row["description"],
            "size": row["size"],
            "created_at": datetime.fromtimestamp(row["mtime_ns"] / 1e9, timezone.utc),
            "status": row["status"],
        }

    def scan_archives(self):
        self._configured()
        with _storage(), self._index_lock():
            require_directory(self.server)
            return _file_io(scan, self.workspace, self.server, self.create_timeout)

    def sync_archives(self):
        rows, _ = self.scan_archives()
        return [self._snapshot_item(row) for row in rows]

    def list_snapshots(self):
        items = self.sync_archives()
        with _storage(), model.database(self.workspace) as db:
            rows = db.execute(
                """SELECT s.*, h.snapshot_key, h.expired, h.snapshot_id AS target_id
                FROM snapshot s
                JOIN snapshot_restore h ON h.id=s.id
                WHERE h.server_dir=? AND s.kind='directory'
                AND s.status='ready' AND h.expired=0
                ORDER BY h.rowid DESC""",
                (str(self.server),),
            ).fetchall()
            for row in rows:
                if self._snapshot_available(row):
                    items.append(self._snapshot_item(row))
        items.sort(key=lambda item: item["created_at"], reverse=True)
        return {"count": len(items), "snapshots": items}

    def check_name(self, db, name, exclude=None):
        if name in model.snapshot_names(db, self.server, exclude):
            raise SnapshotConflict("快照名称已存在，请使用其他名称")

    def update_metadata(self, snapshot_id, changes):
        self._configured()
        with (
            _storage(),
            maintenance_lock(self.workspace, shared=True),
            self._index_lock(),
        ):
            require_directory(self.server)
            _file_io(scan, self.workspace, self.server, self.create_timeout)
            with model.database(self.workspace) as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    """SELECT s.*,h.snapshot_id AS target_id FROM snapshot s
                    LEFT JOIN snapshot_restore h ON h.id=s.id WHERE s.id=?""",
                    (snapshot_id,),
                ).fetchone()
                if row and row["kind"] == "directory":
                    point = db.execute(
                        "SELECT * FROM snapshot_restore WHERE id=? AND server_dir=?",
                        (snapshot_id, str(self.server)),
                    ).fetchone()
                    if not self._snapshot_available(point):
                        raise SnapshotNotFound("快照不存在")
                if not row or row["status"] == "missing":
                    raise SnapshotNotFound("快照不存在，请刷新列表")
                if "display_name" in changes:
                    self.check_name(
                        db,
                        changes["display_name"] or model.default_name(row),
                        snapshot_id,
                    )
                if "tags" in changes:
                    changes = {**changes, "tags": json.dumps(changes["tags"])}
                columns = [
                    name
                    for name in ("display_name", "description", "tags")
                    if name in changes
                ]
                db.execute(
                    f"UPDATE snapshot SET {', '.join(f'{name}=?' for name in columns)} "
                    "WHERE id=?",
                    (*(changes[name] for name in columns), snapshot_id),
                )
                row = db.execute(
                    """SELECT s.*, h.snapshot_id AS target_id FROM snapshot s
                    LEFT JOIN snapshot_restore h ON h.id=s.id WHERE s.id=?""",
                    (snapshot_id,),
                ).fetchone()
        return self._snapshot_item(row)

    def delete(self, snapshot_ids):
        self._configured()
        with (
            _storage(),
            maintenance_lock(self.workspace, shared=True),
        ):
            require_directory(self.server)
            if self.monitor:
                self.monitor.guard()
            with self._index_lock():
                if len(snapshot_ids) > 1:
                    for uid in snapshot_ids:
                        path, key = self._delete_target(uid)
                        if key:
                            _file_io(check_tree, path, key)
                for completed, uid in enumerate(snapshot_ids):
                    try:
                        with _storage():
                            self._delete_locked(uid)
                    except SnapshotError as ex:
                        if len(snapshot_ids) == 1:
                            raise
                        raise type(ex)(
                            f"已完成 {completed}/{len(snapshot_ids)} 个快照删除，"
                            f"第 {completed + 1} 个执行失败：{ex}。请刷新列表核对"
                        ) from ex
                    log.info("已删除快照 %s", uid)

    def _delete_target(self, snapshot_id):
        with model.database(self.workspace) as db:
            point = db.execute(
                """SELECT h.* FROM snapshot_restore h JOIN snapshot s ON s.id=h.id
                    WHERE h.server_dir=? AND h.id=? AND s.kind='directory'""",
                (str(self.server), snapshot_id),
            ).fetchone()
        if point:
            if not self._snapshot_available(point):
                raise SnapshotNotFound("快照不存在")
            path = self._point_path(snapshot_id)
            if self.server.resolve().is_relative_to(path.resolve()):
                raise SnapshotConflict("游戏目录位于快照内")
            return path, point["snapshot_key"]
        path, _ = snapshot_file(self.workspace, self.server, snapshot_id)
        return path, None

    def _delete_locked(self, snapshot_id):
        path, key = self._delete_target(snapshot_id)
        if key:
            _file_io(delete_snapshot, path, key)
        else:
            path.unlink()
        with model.database(self.workspace) as db:
            if key:
                db.execute(
                    "UPDATE snapshot_restore SET expired=1, snapshot_key=NULL "
                    "WHERE id=?",
                    (snapshot_id,),
                )
            db.execute(
                "UPDATE snapshot SET status='missing' WHERE id=?", (snapshot_id,)
            )

    def _snapshot_available(self, row):
        if not row or row["expired"] or not row["snapshot_key"]:
            return False
        try:
            return snapshot_key(self._point_path(row["id"])) == row["snapshot_key"]
        except (OSError, SnapshotError):
            return False

    def _prepare_directories(self):
        with model.database(self.workspace) as db:
            # 旧版本会在成功撤销时移走来源目录，不能重新认领该点。
            legacy = db.execute(
                """SELECT id FROM snapshot_restore WHERE server_dir=?
                   AND created_at IS NULL AND expired=0 AND snapshot_key IS NULL
                   AND state IN ('succeeded','rolled_back')
                   AND id NOT IN (SELECT source_id FROM snapshot_restore
                     WHERE state='rolled_back' AND source_id IS NOT NULL
                     AND created_at IS NULL)""",
                (str(self.server),),
            ).fetchall()
            for row in legacy:
                try:
                    key = snapshot_key(self._point_path(row["id"]))
                except (SnapshotError, OSError):
                    continue
                db.execute(
                    "UPDATE snapshot_restore SET snapshot_key=? WHERE id=?",
                    (key, row["id"]),
                )
            model.expire_points(db, str(self.server), self.max_pre_restore)
        self._clean_expired()

        with model.database(self.workspace) as db:
            rows = db.execute(
                """SELECT * FROM snapshot_restore WHERE server_dir=? AND expired=0
              AND snapshot_key IS NOT NULL AND id NOT IN (SELECT id FROM snapshot)""",
                (str(self.server),),
            ).fetchall()
        for row in rows:
            if self._snapshot_available(row):
                self._index_point(
                    row["id"], self._point_path(row["id"]), row["snapshot_key"]
                )

    def _index_point(self, op, path, key):
        size, stamp = _file_io(point_info, path)
        with model.database(self.workspace) as db:
            db.execute("BEGIN IMMEDIATE")
            model.index_point(db, op, key, size, stamp)

    def _clean_expired(self):
        with model.database(self.workspace) as db:
            rows = db.execute(
                """SELECT id, snapshot_key FROM snapshot_restore WHERE server_dir=?
                   AND expired=1 AND snapshot_key IS NOT NULL
                   AND state IN (
                     'succeeded', 'rolled_back',
                     'succeeded_start_failed', 'succeeded_start_timeout',
                     'rolled_back_start_failed'
                   )""",
                (str(self.server),),
            ).fetchall()
        for row in rows:
            try:
                path = self._point_path(row["id"])
                if self.server.resolve().is_relative_to(path.resolve()):
                    raise SnapshotConflict("游戏目录位于目录快照内")
                if os.path.lexists(path):
                    _file_io(delete_snapshot, path, row["snapshot_key"])
                with model.database(self.workspace) as db:
                    db.execute(
                        "UPDATE snapshot_restore SET snapshot_key=NULL WHERE id=?",
                        (row["id"],),
                    )
            except (SnapshotError, OSError, sqlite3.Error):
                log.warning("过期目录快照 %s 清理未完成，请核对目录", row["id"])

    @staticmethod
    def _operation(row):
        state = row["state"] if row else "idle"
        if state.startswith("rolled_back"):
            state = state.replace("rolled_back", "succeeded", 1)
        return {
            "operation_id": row["id"] if row else None,
            "snapshot_id": row["snapshot_id"] if row else None,
            "state": state,
            "step": row["step"] if row else 0,
            "error": row["error"] if row else None,
            "created_at": row["created_at"] if row else None,
            "restart_after": bool(row["restart_after"]) if row else False,
        }

    def status(self, operation_id=None):
        self._configured()
        with _storage():
            self._check_interrupted()
            with model.database(self.workspace) as db:
                row = db.execute(
                    """SELECT * FROM snapshot_restore WHERE server_dir=?
                       AND (? IS NULL OR id=?) ORDER BY rowid DESC LIMIT 1""",
                    (str(self.server), operation_id, operation_id),
                ).fetchone()
            if operation_id and not row:
                raise SnapshotNotFound("恢复任务不存在")
            return self._operation(row)

    def _check_pending_start(self):
        if has_pending_start(self.workspace):
            raise SnapshotConflict("服务启动结果未确认，暂不能切换存档")

    def _service_restart_after(self):
        self._check_pending_start()
        state = self.control.maintenance_service_state()
        if state not in ("started", "stopped"):
            raise SnapshotConflict("服务正在启动、停止或重启，暂不能切换存档")
        return state == "started"

    def _check_stopped(self):
        self._check_pending_start()
        if self.control.maintenance_service_state() != "stopped":
            raise SnapshotConflict("请先停止服务并等待服务停止完成")

    def _resolve_target(self, target):
        # 完整 UUID 始终能消除短 ID 和显示名称之间的歧义。
        compact = target.replace("-", "").lower()
        prefix = ""
        if re.fullmatch(r"[0-9a-f]{4,32}", compact):
            canonical = str(UUID(compact.ljust(32, "0")))
            if "-" not in target or (
                not target.endswith("-") and canonical.startswith(target.lower())
            ):
                prefix = compact
        rows = self.list_snapshots()["snapshots"]
        if len(prefix) == 32 and any(item["id"] == canonical for item in rows):
            return canonical
        named = [
            item
            for item in rows
            if item["display_name"] == target and item["status"] != "failed"
        ]
        if len(named) > 1:
            raise SnapshotConflict("存在多个同名快照，请使用快照 ID 恢复")
        matches = {item["id"] for item in named}
        if prefix:
            matches.update(
                item["id"]
                for item in rows
                if item["id"].replace("-", "").startswith(prefix)
            )
        if len(matches) > 1:
            raise SnapshotConflict("匹配到多个快照，请使用完整快照 ID 恢复")
        if not matches:
            raise SnapshotNotFound("未找到匹配的快照，请核对名称或 ID")
        return matches.pop()

    def restore(self, snapshot_id, target=None):
        self._configured()
        lock = maintenance_lock(self.workspace)
        with _storage():
            lock.acquire()
            try:
                if self.monitor:
                    self.monitor.guard()
                model.mark_interrupted(self.workspace)
                if model.unsafe_restore(self.workspace):
                    raise SnapshotConflict("存档切换未确认，请先人工核对")
                require_directory(self.server)
                self._migrate_storage()
                self._prepare_directories()
                if target is not None:
                    snapshot_id = self._resolve_target(target)
                key = None
                with model.database(self.workspace) as db:
                    point = db.execute(
                        """SELECT r.* FROM snapshot_restore r
                        JOIN snapshot s ON s.id=r.id
                        WHERE s.kind='directory' AND r.server_dir=? AND r.id=?""",
                        (str(self.server), snapshot_id),
                    ).fetchone()
                if point:
                    if not self._snapshot_available(point):
                        raise SnapshotConflict("目录快照不可用")
                    key = point["snapshot_key"]
                else:
                    snapshot_file(self.workspace, self.server, snapshot_id)
                restart_after = self._service_restart_after()
                operation_id = str(uuid4())
                with model.database(self.workspace) as db:
                    db.execute(
                        """INSERT INTO snapshot_restore
                           (id, server_dir, snapshot_id, state,
                            created_at, restart_after)
                           VALUES (?, ?, ?, 'preparing', ?, ?)""",
                        (
                            operation_id,
                            str(self.server),
                            snapshot_id,
                            datetime.now(timezone.utc).isoformat(),
                            int(restart_after),
                        ),
                    )
                self.task = gevent.spawn(
                    self._run,
                    lock,
                    operation_id,
                    snapshot_id,
                    key,
                    restart_after,
                )
            except BaseException:
                lock.release()
                raise
        return {"operation_id": operation_id, "accepted": True, "in_progress": True}

    def _run(self, lock, op, snapshot_id, key, restart_after):
        moved = []
        created_staging = created_saved = False
        staging = self.root / "staging" / op
        saved = self.root / "directories" / op
        try:
            require_directory(self.server)
            live = [self.server / name for name in ROOTS]
            for path in live:
                require_directory(path)
            self.root.mkdir(exist_ok=True)
            require_directory(self.root)
            reject_mounts(self.root, *live)
            for parent in (staging.parent, saved.parent):
                parent.mkdir(exist_ok=True)
                require_directory(parent)
                if parent.is_mount() or parent.stat().st_dev != self.root.stat().st_dev:
                    raise SnapshotStorageError("存档与恢复工作区需要位于同一挂载")
            staging.mkdir()
            created_staging = True
            if key is not None:
                _file_io(copy_snapshot, self._point_path(snapshot_id), key, staging)
            else:
                model.record_step(self.workspace, op, "extracting")
                path, identity = snapshot_file(self.workspace, self.server, snapshot_id)
                _file_io(extract, path, identity, staging)
                snapshot_file(self.workspace, self.server, snapshot_id)
            for name in ROOTS:
                require_directory(staging / name)
            saved.mkdir()
            created_saved = True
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
                db.execute("BEGIN IMMEDIATE")
                model.index_point(db, op, key, size, stamp)
                result_state = "starting_service" if restart_after else "succeeded"
                result = db.execute(
                    """UPDATE snapshot_restore SET state=?, step=4, snapshot_key=?
                       WHERE id=?""",
                    (
                        result_state,
                        key,
                        op,
                    ),
                )
                if result.rowcount != 1:
                    raise sqlite3.DatabaseError("恢复任务记录缺失")
                model.expire_points(db, str(self.server), self.max_pre_restore)
        except Exception as ex:
            self._compensate(op, moved, ex)
        else:
            if restart_after:
                try:
                    startup_id = self.control.start_for_maintenance()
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
                    if startup_id is None:
                        model.record_step(self.workspace, op, "succeeded", 4)
                    else:
                        self._wait_for_start(op, startup_id)
            log.info("存档切换完成 %s", op)
            with suppress(OSError):
                staging.rmdir()
            self._clean_expired()
        finally:
            lock.release()
            if created_staging and not moved:
                _file_io(shutil.rmtree, staging, True)
            if created_saved and not moved:
                with suppress(OSError):
                    saved.rmdir()

    def _wait_for_start(self, op, startup_id):
        done = Event()
        self.start_waiter = (op, done)
        try:
            with model.database(self.workspace) as db:
                db.execute(
                    "UPDATE snapshot_restore SET startup_id=? WHERE id=?",
                    (startup_id, op),
                )
            # 登记和 Done 日志可能交错，登记后主动核对一次已提交的阶段。
            self.start_requested.set()
            if not done.wait(timeout=self.startup_timeout):
                with model.database(self.workspace) as db:
                    db.execute(
                        """UPDATE snapshot_restore SET state='succeeded_start_timeout',
                        error='存档已恢复，等待服务就绪超时'
                        WHERE id=? AND state='starting_service'""",
                        (op,),
                    )
        finally:
            self.start_waiter = None

    def pending_start(self):
        with model.database(self.workspace) as db:
            return db.execute(
                """SELECT id,startup_id,state FROM snapshot_restore
                WHERE server_dir=? AND startup_id IS NOT NULL
                AND state IN ('starting_service','succeeded_start_timeout')""",
                (str(self.server),),
            ).fetchall()

    def observe_start(self, pending, startup_id, phase):
        # 先读取待确认任务，再检查 Docker，防止旧观测影响新任务。
        for row in pending:
            if phase in ("restarting", "removing"):
                continue
            if startup_id == row["startup_id"]:
                if phase != "started":
                    continue
                state, error = "succeeded", None
            elif row["state"] == "succeeded_start_timeout" and startup_id:
                # 已是另一次启动，停止跟踪，保留原超时结论。
                with model.database(self.workspace) as db:
                    db.execute(
                        """UPDATE snapshot_restore SET startup_id=NULL
                        WHERE id=? AND startup_id=?""",
                        (row["id"], row["startup_id"]),
                    )
                continue
            else:
                state, error = (
                    "succeeded_start_failed",
                    "存档已恢复，本次服务启动已终止",
                )
            with model.database(self.workspace) as db:
                changed = db.execute(
                    """UPDATE snapshot_restore SET startup_id=NULL,
                    state=?,error=? WHERE id=? AND startup_id=?
                    AND state IN ('starting_service','succeeded_start_timeout')""",
                    (state, error, row["id"], row["startup_id"]),
                )
            if (
                changed.rowcount
                and self.start_waiter
                and self.start_waiter[0] == row["id"]
            ):
                self.start_waiter[1].set()

    def _compensate(self, op, moved, error):
        log.error("存档任务 %s 失败 %s", op, type(error).__name__)
        try:
            while moved:
                src, dst = moved[-1]
                _move(dst, src)
                moved.pop()
                model.record_step(self.workspace, op, "compensating", len(moved))
        except (SnapshotError, OSError, sqlite3.Error):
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
            if isinstance(error, SnapshotError)
            else "恢复失败，原存档未修改或已还原"
        )
        model.record_step(self.workspace, op, "failed", error=reason)
