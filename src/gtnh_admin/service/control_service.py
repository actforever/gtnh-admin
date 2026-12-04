"""GTNH 生命周期策略与重启模板。每次操作固定同一目标，不自动重试。"""

from abc import ABC, abstractmethod
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from tempfile import gettempdir

import docker
import portalocker
from gevent import Timeout
from requests.exceptions import RequestException

_LOCK_PATH = Path(gettempdir()) / "redstinger-gtnh-control.lock"


class ControlError(Exception):
    """生命周期控制业务异常。"""


class EngineUnavailable(ControlError):
    """无法访问引擎或获取有效状态。"""


class TargetNotFound(ControlError):
    """配置的容器不存在。"""


class ControlConflict(ControlError):
    """有其他写操作在执行，或当前状态不允许操作。"""


class ControlTimeout(ControlError):
    """发送写命令之前超时。"""


class ControlUncertain(ControlError):
    """已尝试修改，但未确认目标状态。"""


class GTNHControl(ABC):
    @abstractmethod
    def start(self) -> dict:
        """确认运行后返回状态，失败抛出异常。"""

    @abstractmethod
    def stop(self) -> dict:
        """确认停止后返回状态，失败抛出异常。"""

    @abstractmethod
    def status(self) -> dict:
        """返回驱动观察到的服务状态。"""

    def restart(self) -> dict:
        """先确认停止，再启动同一目标。停止失败时不执行启动。"""
        self.stop()
        return self.start()


class DockerGTNHControl(GTNHControl):
    def __init__(self, container):
        self.container = container

    @classmethod
    @contextmanager
    def connect(cls, settings):
        tls = False
        if settings["cert_dir"]:
            root = Path(settings["cert_dir"])
            tls = docker.tls.TLSConfig(
                ca_cert=str(root / "ca.pem"),
                client_cert=(str(root / "cert.pem"), str(root / "key.pem")),
                verify=True,
            )
        with closing(
            docker.DockerClient(
                base_url=settings["engine_url"],
                tls=tls,
                version="auto",
                # SDK 会将 stop 的 -1 加到 HTTP 超时上。
                timeout=settings["timeout"] + 1,
            )
        ) as client:
            client.api.trust_env = False
            client.api.max_redirects = 0
            if docker.utils.version_lt(client.api.api_version, "1.41"):
                raise EngineUnavailable()
            container = client.containers.get(settings["container_name"])
            # Engine 也接受短 ID，必须核对名称，后续操作只使用已解析的 ID。
            if container.name != settings["container_name"]:
                raise TargetNotFound()
            yield cls(container)

    def status(self) -> dict:
        state = self.container.status
        return {"driver": "docker", "state": state, "running": state == "running"}

    def start(self) -> dict:
        if self.container.status == "running":
            return self.status()
        if self.container.status not in ("created", "exited"):
            raise ControlConflict()
        return self._change(start=True)

    def stop(self) -> dict:
        if self.container.status in ("created", "exited"):
            return self.status()
        signal = self.container.attrs["Config"].get("StopSignal") or "SIGTERM"
        if (
            self.container.status != "running"
            or signal not in ("SIGTERM", "15", "SIGINT", "2")
            or self.container.attrs["HostConfig"].get("AutoRemove")
        ):
            raise ControlConflict()
        return self._change(start=False)

    def _change(self, *, start: bool) -> dict:
        try:
            if start:
                self.container.start()
            else:
                # Engine 不因等待超时而强杀。客户端另有总时限。
                self.container.stop(timeout=-1)
            self.container.reload()
            if self.container.status != ("running" if start else "exited"):
                raise ControlUncertain()
            if not start:
                state = self.container.attrs["State"]
                if state["OOMKilled"] or state["ExitCode"] not in (0, 130, 143):
                    raise ControlConflict()
            return self.status()
        except (
            ControlTimeout,
            OSError,
            RequestException,
            docker.errors.DockerException,
            KeyError,
            ValueError,
        ) as exc:
            raise ControlUncertain() from exc


_DRIVERS = {"docker": DockerGTNHControl}


@contextmanager
def control_session(settings: dict, *, write: bool):
    """跨 Gunicorn worker 互斥启停，状态查询不等待写锁。"""
    lock = (
        portalocker.Lock(_LOCK_PATH, mode="a", timeout=0, fail_when_locked=True)
        if write
        else nullcontext()
    )
    try:
        with (
            lock,
            Timeout(settings["timeout"], ControlTimeout()),
            _DRIVERS[settings["driver"]].connect(settings) as control,
        ):
            yield control
    except portalocker.exceptions.AlreadyLocked as exc:
        raise ControlConflict() from exc
    except docker.errors.NotFound as exc:
        raise TargetNotFound() from exc
    except (
        docker.errors.DockerException,
        RequestException,
        OSError,
        KeyError,
        ValueError,
    ) as exc:
        # SDK 自动协商 API 版本时会包装底层异常。
        if isinstance(exc.__cause__, ControlTimeout):
            raise ControlTimeout() from exc
        raise EngineUnavailable() from exc
