"""ServerUtilities ZIP 检查与解压。所有大文件 I/O 由调用方放入线程池。"""

import ntpath
import os
import shutil
import stat
import time
import zipfile
import zlib
from pathlib import Path
from uuid import uuid4

from common import events
from model import database

ROOTS = ("World", "visualprospecting")
_ZIP_ERRORS = (
    zipfile.BadZipFile,
    NotImplementedError,
    EOFError,
    zlib.error,
    ValueError,
)
_MAX_BYTES = 256 * 1024**3


class SnapshotError(Exception):
    """快照业务异常。"""


class SnapshotConflict(SnapshotError):
    """文件、存档或服务状态不允许操作。"""


class SnapshotNotFound(SnapshotError):
    """快照或任务不存在。"""


class SnapshotStorageError(SnapshotError):
    """快照存储不可用。"""


def require_directory(path: Path):
    if path.is_symlink() or path.is_junction() or not path.is_dir():
        raise SnapshotStorageError("存档或快照目录缺失或不安全")


def _identity(info):
    # Windows 的 lstat 与 fstat 对 ctime 定义不同，统一比较创建时间。
    stamp = info.st_birthtime_ns if os.name == "nt" else info.st_ctime_ns
    return f"{info.st_dev}:{info.st_ino}:{stamp}:{info.st_size}:{info.st_mtime_ns}"


def _file_info(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise SnapshotConflict("快照文件类型无效")
    return info


def _members(archive):
    world = prospecting = False
    seen = set()
    total = 0
    for entry in archive.infolist():
        name = entry.orig_filename
        parts = name.removesuffix("/").split("/")
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if (
            name != entry.filename
            or "\\" in name
            or ":" in name
            or any(p in ("", ".", "..") or ntpath.isreserved(p) for p in parts)
            or kind not in (0, stat.S_IFREG, stat.S_IFDIR)
            or entry.flag_bits & 1
            or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        ):
            raise ValueError("ZIP 条目不安全")
        if parts[0] not in ROOTS or entry.is_dir():
            continue
        key = os.path.normcase(name)
        if len(parts) < 2 or key in seen:
            raise ValueError("ZIP 路径冲突")
        seen.add(key)
        total += entry.file_size
        if total > _MAX_BYTES:
            raise ValueError("解压大小超限")
        world |= name == "World/level.dat" and entry.file_size > 0
        prospecting |= parts[0] == "visualprospecting"
        yield entry, parts
    if not world or not prospecting:
        raise ValueError("缺少存档数据")


def _inspect(path, info):
    try:
        with zipfile.ZipFile(path) as archive:
            for _ in _members(archive):
                pass
    except _ZIP_ERRORS:
        return "pending" if time.time() - info.st_mtime < 30 else "invalid"
    return "ready" if _identity(_file_info(path)) == _identity(info) else "pending"


def scan(workspace, server, timeout):
    folder = server / "backups"
    require_directory(folder)
    with database(workspace) as db:
        old = {
            r["filename"]: r
            for r in db.execute(
                "SELECT * FROM snapshot WHERE kind='zip' AND status!='missing'"
            )
        }
    records = []
    for path in folder.iterdir():
        if (
            not path.name.endswith(".zip")
            or ntpath.isreserved(path.name)
            or ":" in path.name
            or "\\" in path.name
        ):
            continue
        try:
            info = _file_info(path)
            identity = _identity(info)
            row = old.get(path.name)
            same = row and row["identity"] == identity
            snapshot_id = row["id"] if same else str(uuid4())
            if same and row["status"] != "pending":
                del old[path.name]
                continue
            status = _inspect(path, info)
        except (FileNotFoundError, SnapshotConflict):
            continue
        old.pop(path.name, None)
        records.append(
            (snapshot_id, path.name, identity, info.st_size, info.st_mtime_ns, status)
        )
    writing = {name for _, name, _, _, _, status in records if status == "pending"}
    with database(workspace) as db:
        db.execute("BEGIN IMMEDIATE")
        tasks = {
            row["filename"]: row
            for row in db.execute(
                "SELECT * FROM snapshot_task WHERE server_dir=?", (str(server),)
            )
        }
        # 手动任务只有通过 ZIP 校验才转为正式索引，日志可以先到或丢失。
        records = [
            (
                tasks[name]["id"] if name in tasks else uid,
                name,
                identity,
                size,
                stamp,
                status,
            )
            for uid, name, identity, size, stamp, status in records
            if name not in tasks or status == "ready"
        ]
        db.executemany(
            "UPDATE snapshot SET status='missing' WHERE id=?",
            [(r["id"],) for r in old.values()],
        )
        db.executemany(
            """INSERT INTO snapshot
               (id, filename, identity, size, mtime_ns, status)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT DO UPDATE SET
                 id=excluded.id,
                 filename=excluded.filename,
                 identity=excluded.identity,
                 size=excluded.size,
                 mtime_ns=excluded.mtime_ns,
                 status=excluded.status,
                 display_name=CASE WHEN snapshot.id=excluded.id
                   THEN snapshot.display_name ELSE NULL END,
                 description=CASE WHEN snapshot.id=excluded.id
                   THEN snapshot.description ELSE NULL END,
                 tags=CASE WHEN snapshot.id=excluded.id
                   THEN snapshot.tags ELSE '[]' END""",
            records,
        )
        # 仅对本轮就绪的文件消费一次命名记录，与索引更新在同一事务内。
        for snapshot_id, filename, _, size, _, status in records:
            if status != "ready":
                continue
            pending = db.execute(
                """DELETE FROM snapshot_task WHERE server_dir=? AND filename=?
                   RETURNING display_name,description,tags,state""",
                (str(server), filename),
            ).fetchone()
            if pending:
                db.execute(
                    """UPDATE snapshot SET display_name=?,description=?,tags=?
                       WHERE id=?""",
                    (*tuple(pending)[:3], snapshot_id),
                )
                events.publish(
                    db,
                    "gtnh.snapshot.created",
                    snapshot_id,
                    source="manual",
                    display_name=pending["display_name"],
                    filename=filename,
                    size=size,
                    late=pending["state"] == "failed",
                )
        failed = db.execute(
            """UPDATE snapshot_task SET state='failed'
               WHERE server_dir=? AND state='creating' AND submitted<=unixepoch()-?
               RETURNING id, filename, display_name""",
            (str(server), timeout),
        ).fetchall()
        for row in failed:
            events.publish(
                db,
                "gtnh.snapshot.failed",
                row["id"],
                filename=row["filename"],
                source="manual",
                display_name=row["display_name"],
            )
        rows = db.execute(
            """SELECT id, filename, size, mtime_ns, status, kind,
                      display_name, description, tags
               FROM snapshot
               WHERE kind='zip' AND status!='missing'
               AND filename NOT IN (SELECT filename FROM snapshot_task
                                    WHERE server_dir=?)
               UNION ALL
               SELECT id, filename, 0, submitted*1000000000, state, 'zip',
                      display_name, description, tags
               FROM snapshot_task WHERE server_dir=?
               ORDER BY mtime_ns DESC, filename DESC""",
            (str(server), str(server)),
        ).fetchall()
        return rows, writing


def snapshot_file(workspace, server, snapshot_id):
    with database(workspace) as db:
        row = db.execute(
            "SELECT * FROM snapshot WHERE id=? AND kind='zip'", (snapshot_id,)
        ).fetchone()
    if not row or row["status"] == "missing":
        raise SnapshotNotFound("快照不存在，请刷新列表")
    if row["status"] != "ready":
        raise SnapshotConflict("快照尚未就绪或无效")
    filename = row["filename"]
    if (
        not filename.endswith(".zip")
        or any(c in filename for c in "/\\:\0")
        or ntpath.isreserved(filename)
        or Path(filename).name != filename
    ):
        raise SnapshotConflict("快照文件名无效")
    folder = server / "backups"
    require_directory(folder)
    path = folder / filename
    try:
        if _identity(_file_info(path)) != row["identity"]:
            raise SnapshotConflict("快照已变化，请刷新列表")
    except FileNotFoundError as ex:
        raise SnapshotNotFound("快照已移除，请刷新列表") from ex
    return path, row["identity"]


def extract(path, identity, staging):
    try:
        with path.open("rb") as source, zipfile.ZipFile(source) as archive:
            if _identity(os.fstat(source.fileno())) != identity:
                raise SnapshotConflict("快照已变化")
            entries = list(_members(archive))
            size = sum(entry.file_size for entry, _ in entries)
            if size + 64 * 1024**2 > shutil.disk_usage(staging).free:
                raise SnapshotStorageError("存档解压空间不足")
            for entry, parts in entries:
                target = staging.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst, length=1024**2)
                    if dst.tell() != entry.file_size:
                        raise SnapshotConflict("快照文件长度不符")
            if _identity(os.fstat(source.fileno())) != identity:
                raise SnapshotConflict("解压期间快照已变化")
    except _ZIP_ERRORS as ex:
        raise SnapshotConflict("快照结构或完整性校验失败") from ex
