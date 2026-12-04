"""GTNH 容器生命周期：后台启停、同步快照及跨 worker 操作互斥。"""

import os
import re
from abc import ABC, abstractmethod
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import docker
import gevent
import portalocker
from gevent import Timeout
from requests.exceptions import RequestException

from utils.config import CONTAINER_NAME_PATTERN, port_bindings
from utils.log import log


class ControlError(Exception):
    """生命周期控制业务异常。"""


class EngineUnavailable(ControlError):
    """无法访问 Docker Engine 或获取有效状态。"""


class TargetNotFound(ControlError):
    """配置的镜像尚未准备好。"""


class ControlConflict(ControlError):
    """容器名称或状态冲突，请检查容器状态与日志。"""


class ControlTimeout(ControlError):
    """查询 Docker Engine 超时。"""


class ControlUncertain(ControlError):
    """操作结果未确认，请查询当前服务状态和日志。"""


def _now():
    return datetime.now(timezone.utc).isoformat()


class GTNHControl(ABC):
    @abstractmethod
    def start(self) -> dict:
        """同步确认状态后提交创建运行任务；已运行时直接返回。"""

    @abstractmethod
    def stop(self) -> dict:
        """同步确认状态后提交停止移除任务；已不存在时直接返回。"""

    @abstractmethod
    def status(self) -> dict:
        """同步读取服务状态快照，不排队执行启停操作。"""

    @abstractmethod
    def info(self) -> dict:
        """返回控制器类型及健康信息。"""

    @abstractmethod
    def restart(self) -> dict:
        """同一个后台任务内先停止并移除，再创建运行。"""


class DockerGTNHControl(GTNHControl):
    def __init__(self, settings, workspace: Path):
        self.settings = settings
        self.options = settings["driver"]["config"]
        self.workspace = workspace
        workspace.mkdir(parents=True, exist_ok=True)
        self.container_name = self._resolve_container_name()
        self.task = None

    def _lock(self):
        return portalocker.Lock(
            self.workspace / "operation.lock",
            mode="a",
            timeout=0,
            fail_when_locked=True,
        )

    def _resolve_container_name(self):
        configured = self.options["container"].get("container_name")
        if configured:
            return configured
        path = self.workspace / "container_name"
        if not path.exists():
            # 复用操作锁协调首次生成；已有文件直接读取，不等待正在执行的任务。
            with portalocker.Lock(
                self.workspace / "operation.lock", mode="a", timeout=5
            ):
                if not path.exists():
                    temporary = self.workspace / f"{uuid4().hex}.tmp"
                    try:
                        with temporary.open("w", encoding="ascii") as file:
                            file.write(f"redstinger-gtnh-{uuid4().hex}")
                            file.flush()
                            os.fsync(file.fileno())
                        os.replace(temporary, path)
                    finally:
                        temporary.unlink(missing_ok=True)
        name = path.read_text(encoding="ascii").strip()
        if re.fullmatch(CONTAINER_NAME_PATTERN, name) is None:
            raise ValueError("持久化容器名称无效，请检查 runtime/gtnh/container_name")
        return name

    @contextmanager
    def _client(self, *, write=False):
        engine = self.options["engine"]
        timeout = self.settings["timeout"] if write else engine["timeout"]
        try:
            tls = False
            if engine["cert_dir"]:
                root = Path(engine["cert_dir"])
                tls = docker.tls.TLSConfig(
                    ca_cert=str(root / "ca.pem"),
                    client_cert=(str(root / "cert.pem"), str(root / "key.pem")),
                    verify=True,
                )
            with (
                Timeout(timeout, ControlTimeout()),
                closing(
                    docker.DockerClient(
                        base_url=engine["url"],
                        tls=tls,
                        version="auto",
                        timeout=timeout + 1,
                    )
                ) as client,
            ):
                client.api.trust_env = False
                client.api.max_redirects = 0
                if docker.utils.version_lt(client.api.api_version, "1.41"):
                    raise EngineUnavailable()
                yield client
        except (
            docker.errors.DockerException,
            RequestException,
            OSError,
            KeyError,
            ValueError,
        ) as exc:
            if isinstance(exc.__cause__, ControlTimeout):
                raise ControlTimeout() from exc
            raise EngineUnavailable() from exc

    def _container(self, client):
        name = self.container_name
        try:
            container = client.containers.get(name)
        except docker.errors.NotFound:
            return None
        if container.name != name:
            raise ControlConflict()
        return container

    @staticmethod
    def _state(container):
        state = container.status if container else "absent"
        return {
            "state": state,
            "running": state == "running",
            "container_id": container.id if container else None,
            "checked_at": _now(),
        }

    def status(self):
        with self._client() as client:
            return self._state(self._container(client))

    def info(self):
        started = perf_counter()
        result = {
            "type": "docker",
            "url": self.options["engine"]["url"],
            "healthy": False,
        }
        try:
            with self._client() as client:
                details = client.info()
                result.update(
                    healthy=True,
                    engine={
                        key: details.get(source)
                        for key, source in (
                            ("version", "ServerVersion"),
                            ("os", "OSType"),
                            ("architecture", "Architecture"),
                            ("cpus", "NCPU"),
                            ("memory_bytes", "MemTotal"),
                        )
                    },
                )
        except ControlError as exc:
            result.update(error=type(exc).__name__, message=type(exc).__doc__)
        result["elapsed_ms"] = round((perf_counter() - started) * 1000, 3)
        return result

    def start(self):
        return self._submit("start")

    def stop(self):
        return self._submit("stop")

    def restart(self):
        return self._submit("restart")

    def _submit(self, action):
        lock = self._lock()
        try:
            lock.acquire()
        except portalocker.exceptions.AlreadyLocked:
            return {
                "accepted": False,
                "in_progress": True,
                "message": "已有启动/停止操作正在执行，请等待",
            }
        handed_off = False
        try:
            if action in ("start", "stop"):
                state = self.status()
                if (action == "start" and state["running"]) or (
                    action == "stop" and state["state"] == "absent"
                ):
                    return {
                        "accepted": False,
                        "in_progress": False,
                        "message": (
                            "服务已经启动" if action == "start" else "服务已经停止"
                        ),
                    }
                if action == "start" and state["state"] != "absent":
                    raise ControlConflict()
            self.task = gevent.spawn(self._run, action, lock)
            handed_off = True
        finally:
            if not handed_off:
                lock.release()
        return {
            "accepted": True,
            "in_progress": True,
            "message": "操作已接受，请通过 status 查询服务状态",
        }

    def _run(self, action, lock):
        written = False
        try:
            with self._client(write=True) as client:
                # 外部 Docker 操作不受本地锁约束，执行前再次读取当前目标。
                container = self._container(client)
                if action in ("stop", "restart") and container is not None:
                    self._check_stop(container)
                    written = True
                    self._stop(container, client)
                    container = None
                if action in ("start", "restart"):
                    if container is not None and container.status != "running":
                        raise ControlConflict()
                    if container is None:
                        try:
                            image = client.images.get(
                                self.options["container"]["image"]
                            )
                        except docker.errors.ImageNotFound as exc:
                            raise TargetNotFound() from exc
                        signal = (
                            image.attrs.get("Config", {}).get("StopSignal") or "SIGTERM"
                        )
                        if signal not in ("SIGTERM", "SIGINT", "15", "2"):
                            raise ControlConflict()
                        written = True
                        container = client.containers.create(
                            image.id, **self._create_options()
                        )
                        container.start()
                        container.reload()
                        if container.status != "running":
                            raise ControlUncertain()
                result = self._state(container)
            log.info(
                "GTNH %s 完成：%s (%s)", action, self.container_name, result["state"]
            )
            return {"status": "succeeded", "result": result}
        except Exception as exc:
            error = exc if isinstance(exc, ControlError) else EngineUnavailable()
            if written and isinstance(error, (EngineUnavailable, ControlTimeout)):
                error = ControlUncertain()
            # 日志只记录安全的业务错误，不输出 SDK 原始异常或容器环境。
            log.error(
                "GTNH %s 失败：%s，%s：%s",
                action,
                self.container_name,
                type(error).__name__,
                type(error).__doc__,
            )
            return {
                "status": "uncertain"
                if isinstance(error, ControlUncertain)
                else "failed",
                "error": type(error).__name__,
            }
        finally:
            lock.release()

    def _create_options(self):
        options = self.options["container"]
        result = {
            "name": self.container_name,
            "command": options["command"],
            "entrypoint": options["entrypoint"],
            "network_mode": options["network_mode"],
            "ports": port_bindings(options["ports"]),
            "volumes": options["volumes"],
            "environment": options["environment"],
            "labels": options.get("labels") or {},
            "auto_remove": False,
        }
        for key in (
            "working_dir",
            "user",
            "hostname",
            "init",
            "tty",
            "stdin_open",
            "read_only",
            "mem_limit",
            "mem_reservation",
            "shm_size",
            "pids_limit",
            "dns",
            "extra_hosts",
        ):
            if options.get(key) is not None:
                result[key] = options[key]
        if options.get("cpus") is not None:
            result["nano_cpus"] = int(options["cpus"] * 1_000_000_000)
        if options.get("restart") is not None:
            name, _, retries = options["restart"].partition(":")
            result["restart_policy"] = {
                "Name": name,
                "MaximumRetryCount": int(retries or 0),
            }
        # Compose 指定 entrypoint 后不再沿用镜像 CMD。
        if options["entrypoint"] is not None and options["command"] is None:
            result["command"] = []
        return result

    @staticmethod
    def _check_stop(container):
        signal = container.attrs["Config"].get("StopSignal") or "SIGTERM"
        state = container.attrs["State"]
        if (
            container.status not in ("running", "restarting", "created", "exited")
            or signal not in ("SIGTERM", "SIGINT", "15", "2")
            or container.attrs["HostConfig"].get("AutoRemove")
            or (
                container.status == "exited"
                and (state["OOMKilled"] or state["ExitCode"] not in (0, 130, 143))
            )
        ):
            raise ControlConflict()

    def _stop(self, container, client):
        if container.status in ("running", "restarting"):
            # 不在等待超时后强杀；客户端超时不会撤销 Engine 已接收的停止。
            container.stop(timeout=-1)
            container.reload()
            if container.status != "exited":
                raise ControlUncertain()
            self._check_stop(container)
        container.remove(v=False, force=False)
        try:
            client.containers.get(container.id)
        except docker.errors.NotFound:
            return
        raise ControlUncertain()
