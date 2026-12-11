"""历史回滚点的目录校验、独立副本与过期清理。"""

import os
import re
import shutil
import stat
import sys
from pathlib import Path
from uuid import UUID

from gtnh_admin.service.backup_files import ROOTS, BackupConflict, require_directory


def snapshot_path(root, operation_id):
    try:
        if str(UUID(operation_id)) != operation_id:
            raise ValueError
    except ValueError as ex:
        raise BackupConflict("回滚点 ID 无效") from ex
    require_directory(root)
    require_directory(root / "rollback")
    return root / "rollback" / operation_id


def snapshot_key(path):
    parts = []
    for directory in (path, *(path / name for name in ROOTS)):
        require_directory(directory)
        info = directory.stat()
        parts.append(f"{info.st_dev}:{info.st_ino}")
    if {entry.name for entry in path.iterdir()} != set(ROOTS):
        raise BackupConflict("回滚点目录内容异常")
    return "/".join(parts)


def _check_tree(path, expected):
    if snapshot_key(path) != expected:
        raise BackupConflict("回滚点目录已变化")
    # 同一设备的 bind mount 无法通过 st_dev 或 ismount 可靠识别。
    if sys.platform.startswith("linux"):
        location = os.fsencode(path.resolve())
        for line in Path("/proc/self/mountinfo").read_bytes().splitlines():
            target = re.sub(
                rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), line.split()[4]
            )
            if target == location or target.startswith(location + b"/"):
                raise BackupConflict("回滚点包含挂载目录")

    def raise_error(error):
        raise error

    device = path.parent.stat().st_dev
    if path.stat().st_dev != device or path.is_mount():
        raise BackupConflict("回滚点位于其他挂载")
    for parent, dirs, files in path.walk(on_error=raise_error):
        for name in dirs + files:
            item = parent / name
            info = item.lstat()
            mode = info.st_mode
            if info.st_dev != device or (stat.S_ISDIR(mode) and item.is_mount()):
                raise BackupConflict("回滚点包含挂载目录")
            if item.is_junction() or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise BackupConflict("回滚点包含链接或特殊文件")


def delete_snapshot(path, expected):
    _check_tree(path, expected)
    shutil.rmtree(path)


def copy_snapshot(path, expected, staging):
    _check_tree(path, expected)
    for name in ROOTS:
        shutil.copytree(path / name, staging / name)
