"""启停共享维护锁，恢复、撤销和资源清理独占。"""

from pathlib import Path

import portalocker


def has_pending_start(workspace: Path) -> bool:
    return any(
        p.name.startswith("start-") and p.suffix == ".pending"
        for p in workspace.iterdir()
    )


def maintenance_lock(workspace: Path, *, shared=False):
    mode = portalocker.LOCK_SH if shared else portalocker.LOCK_EX
    return portalocker.Lock(
        workspace / "maintenance.lock",
        mode="a+b",
        timeout=0,
        flags=mode | portalocker.LOCK_NB,
    )
