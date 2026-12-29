"""历史目录快照的目录校验、独立副本与过期清理。"""

import os
import re
import shutil
import stat
import sys
from pathlib import Path
from uuid import UUID

from service.snapshot_files import ROOTS, SnapshotConflict, require_directory


def snapshot_path(root, legacy_root, operation_id):
    try:
        if str(UUID(operation_id)) != operation_id:
            raise ValueError
    except ValueError as ex:
        raise SnapshotConflict("目录快照 ID 无效") from ex
    # 旧还原点保留原 inode 和校验键，不跨挂载搬迁。
    found = None
    for base in (root, legacy_root):
        if not os.path.lexists(base):
            continue
        require_directory(base)
        parent = base / "directories"
        if not os.path.lexists(parent):
            continue
        require_directory(parent)
        path = parent / operation_id
        if os.path.lexists(path):
            if found is not None:
                raise SnapshotConflict("新旧还原点 ID 冲突，请人工核对")
            found = path
    if found is None:
        raise SnapshotConflict("目录快照不存在")
    return found


def snapshot_key(path):
    parts = []
    for directory in (path, *(path / name for name in ROOTS)):
        require_directory(directory)
        info = directory.stat()
        parts.append(f"{info.st_dev}:{info.st_ino}")
    if {entry.name for entry in path.iterdir()} != set(ROOTS):
        raise SnapshotConflict("目录快照目录内容异常")
    return "/".join(parts)


def reject_mounts(*paths):
    # 同一设备的 bind mount 无法通过 st_dev 或 ismount 可靠识别。
    if sys.platform.startswith("linux"):
        locations = [os.fsencode(path.resolve()) for path in paths]
        for line in Path("/proc/self/mountinfo").read_bytes().splitlines():
            target = re.sub(
                rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), line.split()[4]
            )
            if any(target == loc or target.startswith(loc + b"/") for loc in locations):
                raise SnapshotConflict("存档或快照包含独立挂载，无法安全切换")
    for path in paths:
        if path.is_mount() or path.stat().st_dev != path.parent.stat().st_dev:
            raise SnapshotConflict("存档与恢复工作区需要位于同一挂载")


def check_tree(path, expected):
    if snapshot_key(path) != expected:
        raise SnapshotConflict("目录快照目录已变化")
    reject_mounts(path)

    def raise_error(error):
        raise error

    device = path.parent.stat().st_dev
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
    check_tree(path, expected)
    shutil.rmtree(path)


def copy_snapshot(path, expected, staging):
    check_tree(path, expected)
    for name in ROOTS:
        shutil.copytree(path / name, staging / name)
