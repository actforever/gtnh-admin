"""GTNH 容器生命周期：后台启停与同步状态快照。"""

import os
import re
from abc import ABC, abstractmethod
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from http import HTTPStatus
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


STATE_MESSAGES = {
    "absent": "容器不存在或已被移除",
    "created": "容器已创建，尚未启动",
    "running": "容器正在运行",
    "paused": "容器已暂停",
    "restarting": "容器正在重启",
    "removing": "正在移除容器",
    "exited": "容器已停止，尚未移除",
    "dead": "容器处于 dead 状态",
}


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

    def _resolve_container_name(self):
        configured = self.options["container"].get("container_name")
        if configured:
            return configured
        path = self.workspace / "container_name"
        if not path.exists():
            # 只锁定名称首次生成，已有名称直接读取；启停操作不使用此锁。
            with portalocker.Lock(
                self.workspace / "container_name.lock", mode="a", timeout=5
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
        except docker.errors.APIError as exc:
            if exc.status_code == HTTPStatus.CONFLICT:
                raise ControlConflict() from exc
            raise EngineUnavailable() from exc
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
            "message": STATE_MESSAGES.get(state, "未知容器状态"),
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
        snapshot = self.status()
        state = snapshot["state"]
        result = {
            "accepted": False,
            "in_progress": False,
            "state": state,
            "message": snapshot["message"],
        }
        if state == "removing":
            result["in_progress"] = True
            if action != "stop":
                verb = "启动" if action == "start" else "重启"
                result["message"] += f"，移除完成后请重新提交{verb}操作"
            return result
        if action == "start":
            if state == "running":
                result["message"] = "服务已经启动"
                return result
            if state != "absent":
                raise ControlConflict(f"{snapshot['message']}，请先停止并移除容器")
            message = "容器不存在，已提交创建并启动操作"
        elif action == "stop":
            if state == "absent":
                result["message"] = "服务已经停止，容器不存在或已被移除"
                return result
            message = (
                f"{snapshot['message']}，已提交移除操作"
                if state in ("created", "exited")
                else "已提交停止并移除容器操作"
            )
        else:
            message = "已提交停止、移除并重新启动容器操作"
        self.task = gevent.spawn(self._run, action)
        result.update(accepted=True, in_progress=True, message=message)
        return result

    def _run(self, action):
        written = False
        try:
            with self._client(write=True) as client:
                # 执行前再次读取目标，后续操作固定容器 ID。
                container = self._container(client)
                removing = container is not None and container.status == "removing"
                if (
                    action in ("stop", "restart")
                    and container is not None
                    and not removing
                ):
                    self._check_stop(container)
                    written = True
                    removing = not self._stop(container)
                    container = None
                if removing:
                    message = "正在移除容器"
                    if action != "stop":
                        message += "，本次启动或重启未执行，请在移除完成后重新提交"
                    log.info("GTNH %s：%s，%s", action, self.container_name, message)
                    return {"status": "in_progress", "message": message}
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
                        try:
                            container.start()
                        except docker.errors.NotFound as exc:
                            raise ControlConflict("容器已不存在，启动未完成") from exc
            log.info("GTNH %s 命令执行完成：%s", action, self.container_name)
            return {"status": "succeeded"}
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
                str(error) or type(error).__doc__,
            )
            return {
                "status": "uncertain"
                if isinstance(error, ControlUncertain)
                else "failed",
                "error": type(error).__name__,
            }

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
        # 已停止的容器只需删除，不以退出原因或停止配置阻止清理。
        if container.status in ("created", "exited"):
            return
        signal = container.attrs["Config"].get("StopSignal") or "SIGTERM"
        if (
            container.status not in ("running", "restarting")
            or signal not in ("SIGTERM", "SIGINT", "15", "2")
            or container.attrs["HostConfig"].get("AutoRemove")
        ):
            raise ControlConflict()

    def _stop(self, container) -> bool:
        """返回是否已移除；False 表示其他请求正在移除。"""
        try:
            if container.status in ("running", "restarting"):
                # 沿用容器/Engine 的停止宽限期，避免覆盖为无限等待。
                container.stop()
            try:
                container.remove(v=False, force=False)
            except docker.errors.APIError as exc:
                # 只识别同一容器的并发删除；其他 409 仍是操作冲突。
                if exc.status_code == HTTPStatus.CONFLICT and exc.explanation == (
                    f"removal of container {container.id} is already in progress"
                ):
                    return False
                raise
        except docker.errors.NotFound:
            log.info("GTNH stop：%s，容器不存在或已被移除", self.container_name)
        return True
