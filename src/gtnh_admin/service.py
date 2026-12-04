"""GTNH 容器生命周期：后台启停、同步快照及跨 worker 操作互斥。"""

import json
import os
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

from utils.config import port_bindings
from utils.log import log

_OWNER_LABEL = "io.redstinger.gtnh-control.owner"


class ControlError(Exception):
    """生命周期控制业务异常。"""


class EngineUnavailable(ControlError):
    """无法访问 Docker Engine 或获取有效状态。"""


class TargetNotFound(ControlError):
    """配置的镜像尚未准备好。"""


class ControlConflict(ControlError):
    """容器归属或状态冲突，请检查容器状态与日志。"""


class ControlTimeout(ControlError):
    """查询 Docker Engine 超时。"""


class ControlUncertain(ControlError):
    """操作结果未确认，请先查询状态和日志，不要直接重试。"""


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
        # 所有 worker 共用持久标识，应用重启后仍能辨认自己创建的容器。
        with portalocker.Lock(workspace / "owner.lock", mode="a", timeout=5):
            path = workspace / "owner"
            if not path.exists():
                path.write_text(uuid4().hex, encoding="ascii")
            self.owner = path.read_text(encoding="ascii").strip()
            if len(self.owner) != 32 or any(
                c not in "0123456789abcdef" for c in self.owner
            ):
                raise ValueError("GTNH 控制器归属标识损坏，请恢复 runtime 目录")
        self.operation_path = workspace / "operation.json"
        self.task = None

    def _lock(self):
        return portalocker.Lock(
            self.workspace / "operation.lock",
            mode="a",
            timeout=0,
            fail_when_locked=True,
        )

    def _read_operation(self):
        if not self.operation_path.exists():
            return None
        try:
            result = json.loads(self.operation_path.read_text(encoding="utf-8"))
            if (
                not isinstance(result, dict)
                or not {"id", "action", "status", "unconfirmed_stop"} <= result.keys()
                or not isinstance(result["id"], str)
                or result["action"] not in ("start", "stop", "restart")
                or result["status"]
                not in ("running", "succeeded", "failed", "uncertain", "interrupted")
                or not isinstance(result["unconfirmed_stop"], bool)
            ):
                raise ValueError
            return result
        except (OSError, ValueError) as exc:
            raise ControlUncertain() from exc

    def _write_operation(self, operation):
        temporary = self.workspace / f"{uuid4().hex}.tmp"
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as file:
                json.dump(operation, file, ensure_ascii=False)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.operation_path)
        finally:
            temporary.unlink(missing_ok=True)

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
        name = self.options["container"]["container_name"]
        try:
            container = client.containers.get(name)
        except docker.errors.NotFound:
            return None
        if container.name != name or container.labels.get(_OWNER_LABEL) != self.owner:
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
            operation = self._read_operation()
            return {
                "accepted": False,
                "in_progress": True,
                "operation": (
                    operation
                    if operation and operation["status"] == "running"
                    else None
                ),
                "message": "已有启动/停止操作正在执行，请等待",
            }
        handed_off = False
        try:
            previous = self._read_operation()
            if previous and previous["status"] == "running":
                # 已获得锁，残留 running 属于中断任务；只记录中断，不恢复执行。
                previous.update(
                    status="interrupted",
                    finished_at=_now(),
                    error="ControlUncertain",
                    message="执行进程已中断，请核对容器状态和日志",
                )
                self._write_operation(previous)
            if action in ("start", "stop"):
                state = self.status()
                if (
                    previous
                    and previous["unconfirmed_stop"]
                    and state["state"] not in ("absent", "created", "exited")
                ):
                    raise ControlUncertain()
                if (action == "start" and state["running"]) or (
                    action == "stop" and state["state"] == "absent"
                ):
                    return {
                        "accepted": False,
                        "in_progress": False,
                        "operation": None,
                        "message": (
                            "服务已经启动" if action == "start" else "服务已经停止"
                        ),
                    }
                if action == "start" and state["state"] != "absent":
                    raise ControlConflict()
            operation = {
                "id": uuid4().hex,
                "action": action,
                "status": "running",
                "started_at": _now(),
                "finished_at": None,
                "error": None,
                "unconfirmed_stop": bool(previous and previous.get("unconfirmed_stop")),
                "message": "操作已接受，请通过 status 查询服务状态",
            }
            # 预检查只读；写盘成功后才派发写任务，锁持续持有到任务结束。
            self._write_operation(operation)
            self.task = gevent.spawn(self._run, action, operation, lock)
            handed_off = True
        finally:
            if not handed_off:
                lock.release()
        return {
            "accepted": True,
            "in_progress": True,
            "operation": operation.copy(),
            "message": operation["message"],
        }

    def _run(self, action, operation, lock):
        written = False
        try:
            with self._client(write=True) as client:
                container = self._container(client)
                if (
                    operation["unconfirmed_stop"]
                    and container is not None
                    and container.status not in ("created", "exited")
                ):
                    # 旧 stop 可能仍在 Engine 中执行，禁止重复停止或接着启动。
                    raise ControlUncertain()
                if action in ("stop", "restart") and container is not None:
                    self._check_stop(container)
                    operation["unconfirmed_stop"] = True
                    self._write_operation(operation)
                    written = True
                    self._stop(container, client)
                    container = None
                    operation["unconfirmed_stop"] = False
                if container is None:
                    operation["unconfirmed_stop"] = False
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
                operation.update(
                    status="succeeded",
                    message="操作完成",
                    result=self._state(container),
                )
        except Exception as exc:
            if isinstance(exc, ControlError):
                error = exc
            else:
                # 不把 SDK 原始异常、容器环境或凭据写入日志和任务记录。
                error = EngineUnavailable()
                log.error("GTNH 后台操作异常：%s", type(exc).__name__)
            if written and isinstance(error, (EngineUnavailable, ControlTimeout)):
                error = ControlUncertain()
            operation.update(
                status="uncertain" if isinstance(error, ControlUncertain) else "failed",
                error=type(error).__name__,
                message=type(error).__doc__,
            )
        finally:
            operation["finished_at"] = _now()
            try:
                self._write_operation(operation)
            finally:
                lock.release()

    def _create_options(self):
        options = self.options["container"]
        result = {
            "name": options["container_name"],
            "command": options["command"],
            "entrypoint": options["entrypoint"],
            "network_mode": options["network_mode"],
            "ports": port_bindings(options["ports"]),
            "volumes": options["volumes"],
            "environment": options["environment"],
            "labels": (options.get("labels") or {}) | {_OWNER_LABEL: self.owner},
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
