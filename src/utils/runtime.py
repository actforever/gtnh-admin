"""所有模块共用的运行目录，位置不随启动工作目录变化。"""

from pathlib import Path

RUNTIME_PATH = Path(__file__).resolve().parents[2] / "runtime"


def init_runtime() -> Path:
    """启动时创建根目录；模块按需创建自己的子目录。"""
    RUNTIME_PATH.mkdir(parents=True, exist_ok=True)
    return RUNTIME_PATH
