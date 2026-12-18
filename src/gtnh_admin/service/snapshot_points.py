"""历史目录快照的目录校验、独立副本与过期清理。"""

import os
import re
import shutil
import stat
import sys
from pathlib import Path
from uuid import UUID

from gtnh_admin.service.snapshot_files import ROOTS, SnapshotConflict, require_directory


def snapshot_path(root, operation_id):
    try:
        if str(UUID(operation_id)) != operation_id:
            raise ValueError
    except ValueError as ex:
        raise SnapshotConflict("目录快照 ID 无效") from ex
    require_directory(root)
    require_directory(root / "directories")
    return root / "directories" / operation_id


def snapshot_key(path):
    parts = []
    for directory in (path, *(path / name for name in ROOTS)):
        require_directory(directory)
        info = directory.stat()
        parts.append(f"{info.st_dev}:{info.st_ino}")
    if {entry.name for entry in path.iterdir()} != set(ROOTS):
        raise SnapshotConflict("目录快照目录内容异常")
    return "/".join(parts)


def _check_tree(path, expected):
    if snapshot_key(path) != expected:
        raise SnapshotConflict("目录快照目录已变化")
    # 同一设备的 bind mount 无法通过 st_dev 或 ismount 可靠识别。
    if sys.platform.startswith("linux"):
        location = os.fsencode(path.resolve())
        for line in Path("/proc/self/mountinfo").read_bytes().splitlines():
            target = re.sub(
                rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), line.split()[4]
            )
            if target == location or target.startswith(location + b"/"):
                raise SnapshotConflict("目录快照包含挂载目录")

    def raise_error(error):
        raise error

    device = path.parent.stat().st_dev
    if path.stat().st_dev != device or path.is_mount():
        raise SnapshotConflict("目录快照位于其他挂载")
    for parent, dirs, files in path.walk(on_error=raise_error):
        for name in dirs + files:
            item = parent / name
            info = item.lstat()
            mode = info.st_mode
            if info.st_dev != device or (stat.S_ISDIR(mode) and item.is_mount()):
                raise SnapshotConflict("目录快照包含挂载目录")
            if item.is_junction() or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise SnapshotConflict("目录快照包含链接或特殊文件")


def delete_snapshot(path, expected):
    _check_tree(path, expected)
    shutil.rmtree(path)


def copy_snapshot(path, expected, staging):
    _check_tree(path, expected)
    for name in ROOTS:
        shutil.copytree(path / name, staging / name)
