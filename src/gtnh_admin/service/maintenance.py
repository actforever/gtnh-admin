"""启动和重启共享维护锁，恢复和撤销独占。"""

from pathlib import Path

import portalocker


def maintenance_lock(workspace: Path, *, shared=False):
    mode = portalocker.LOCK_SH if shared else portalocker.LOCK_EX
    return portalocker.Lock(
        workspace / "maintenance.lock",
        mode="a+b",
        timeout=0,
        flags=mode | portalocker.LOCK_NB,
    )
