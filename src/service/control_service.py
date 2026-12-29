"""GTNH 容器生命周期：后台启停与同步状态快照。"""

import os
import re
import sqlite3
from abc import ABC, abstractmethod
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timezone
from http import HTTPStatus
from pathlib import Path
from struct import error as StructError
from time import perf_counter
from uuid import uuid4

import docker
import gevent
import portalocker
from gevent import Timeout
from requests.exceptions import RequestException

from core.lifecycle_events import running_phase
from model import active_operation, unsafe_restore
from service.maintenance import has_pending_start, maintenance_lock
from utils.config import CONTAINER_NAME_PATTERN, port_bindings
from utils.log import log


class ControlError(Exception):
    """生命周期控制业务异常。"""


class EngineUnavailable(ControlError):
    """服务控制器不可用"""


class TargetNotFound(ControlError):
    """服务目标不存在"""


class ControlConflict(ControlError):
    """服务名称或状态冲突"""


class ControlTimeout(ControlError):
    """服务控制请求超时"""


class ControlUncertain(ControlError):
    """操作结果未确认"""


_SAFE_STOP_SIGNALS = ("SIGTERM", "SIGINT", "15", "2")


class ContainerState:
    def __init__(self, container=None):
        self.container = container
        self.name = container.status if container else "absent"
        self.running = self.name == "running"
        self.in_progress = self.name == "removing"

    def validate(self):
        if self.name not in ("running", "restarting", "created", "exited"):
            raise ControlConflict("服务状态异常，无法执行操作")
        signal = self.container.attrs["Config"].get("StopSignal") or "SIGTERM"
        if signal not in _SAFE_STOP_SIGNALS or self.container.attrs["HostConfig"].get(
            "AutoRemove"
        ):
            raise ControlConflict()


def _now():
    return datetime.now(timezone.utc).isoformat()


class GTNHControl(ABC):
    @abstractmethod
    def iter_stdout(self, since: str, *, follow=False):
        """按时间顺序返回 UTC 时间戳和完整行，follow 时持续读取到服务退出。"""

    @abstractmethod
    def logs(self, lines: int = 10, skip: int = 0) -> list[str]:
        """从末尾跳过 skip 行，按原顺序返回最近的服务日志。"""

    @abstractmethod
    def validate(self):
        """检查并按需准备服务资源，不启动服务。"""

    @abstractmethod
    def start(self) -> dict:
        """同步确认状态后提交启动任务；已运行时直接返回。"""

    @abstractmethod
    def stop(self) -> dict:
        """同步确认状态后提交停止任务；已停止时直接返回。"""

    @abstractmethod
    def status(self) -> dict:
        """同步读取服务状态快照，不排队执行启停操作。"""

    @abstractmethod
    def info(self) -> dict:
        """返回控制器健康状态与响应耗时。"""

    @abstractmethod
    def restart(self) -> dict:
        """同一个后台任务内停止并重新启动已有服务。"""

    @abstractmethod
    def cleanup(self) -> dict:
        """同步清理已停止服务的资源。"""

    @abstractmethod
    def stop_for_maintenance(self) -> None:
        """在调用方持有存档独占锁时停止并等待服务进入 stopped。"""

    @abstractmethod
    def start_for_maintenance(self) -> None:
        """在调用方持有存档独占锁时启动并等待服务进入 started。"""

    @abstractmethod
    def maintenance_service_state(self) -> str:
        """忽略存档任务显示阶段，返回 started/stopped 或不可切换阶段。"""


class DockerGTNHControl(GTNHControl):
    """
    基于 Docker 容器的 GTNH 生命周期控制器
    """

    def __init__(
        self,
        settings,
        workspace: Path,
        *,
        engine_timeout: float,
        control_timeout: float,
    ):
        self.settings = settings
        self.engine_timeout = engine_timeout
        self.control_timeout = control_timeout
        self.driver_config = settings["driver"]["config"]
        self.workspace = workspace
        workspace.mkdir(parents=True, exist_ok=True)
        self.container_name = (
            self._resolve_container_name()
        )  # 处理器启动时获取服务容器名称
        self.task = None
        self.snapshot_guard = None

    def iter_stdout(self, since: str, *, follow=False):
        """支持有限补读与持续跟随。建立连接后长流不受单次查询时限限制。"""
        with self._client(timeout=self.engine_timeout, streaming=follow) as client:
            container = self._container(client)
            if container is None or (follow and container.status != "running"):
                return
            # SDK 的 since 只用整秒，保留同秒重叠部分供游标去重。
            start = int(datetime.fromisoformat(since).timestamp()) if since else None
            chunks = container.logs(
                stdout=True,
                stderr=False,
                stream=True,
                follow=follow,
                timestamps=True,
                since=start,
            )
            try:
                yield from self._stdout_lines(chunks)
            except StructError as ex:
                raise EngineUnavailable() from ex
            finally:
                if hasattr(chunks, "close"):
                    with suppress(OSError, docker.errors.DockerException):
                        chunks.close()

    def logs(self, lines: int = 10, skip: int = 0) -> list[str]:
        with self._client(timeout=self.engine_timeout) as client:
            container = self._container(client)
            if container is None:
                return []
            try:
                output = container.logs(
                    stdout=True,
                    stderr=True,
                    stream=False,
                    follow=False,
                    timestamps=False,
                    tail=lines + skip,
                )
            except StructError as ex:
                raise EngineUnavailable() from ex
            records = output.splitlines()
            page = records[-(lines + skip) : -skip or None]
            text = b"\n".join(page).decode("utf8", "replace")
            text = re.sub(r"\x1b\[[0-9;]*m", "", text)
            raw = text.encode("utf8")
            if len(raw) > 8192:
                text = "…" + raw[-8189:].decode("utf8", "ignore")
            return text.split("\n") if page else []

    @staticmethod
    def _stdout_lines(chunks):
        pending = b""
        for chunk in chunks:
            lines = (pending + chunk).split(b"\n")
            pending = lines.pop()
            for line in lines:
                stamp, sep, text = line.partition(b" ")
                if sep:
                    yield (
                        stamp.decode("ascii"),
                        text.decode("utf8", "replace").rstrip("\r"),
                    )

    def _check_snapshot(self):
        if self.snapshot_guard:
            self.snapshot_guard()

    def _resolve_container_name(self):
        configured = self.driver_config["container"].get("container_name")
        if configured:
            return configured

        path = self.workspace / "container_name"
        if not path.exists():
            self._init_container_name(path)

        name = path.read_text(encoding="ascii").strip()
        if re.fullmatch(CONTAINER_NAME_PATTERN, name) is None:
            raise ValueError("持久化容器名称无效，请检查 runtime/gtnh/container_name")
        return name

    def _init_container_name(self, path: Path):
        # 只锁定名称首次生成，已有名称直接读取；启停操作不使用此锁。
        with portalocker.Lock(
            self.workspace / "container_name.lock", mode="a", timeout=5
        ):
            if path.exists():
                return
            temporary = self.workspace / f"{uuid4().hex}.tmp"
            try:
                with temporary.open("w", encoding="ascii") as file:
                    file.write(f"gtnh-admin-{uuid4().hex}")
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)

    @contextmanager
    def _client(self, *, timeout: float, streaming=False):
        engine = self.driver_config["engine"]
        try:
            tls = False
            if engine["cert_dir"]:  # 启用 TLS
                root = Path(engine["cert_dir"])
                tls = docker.tls.TLSConfig(
                    ca_cert=str(root / "ca.pem"),
                    client_cert=(str(root / "cert.pem"), str(root / "key.pem")),
                    verify=True,
                )
            with (
                Timeout(timeout, ControlTimeout()) as deadline,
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
                if streaming:
                    deadline.cancel()
                yield client

        except docker.errors.APIError as ex:
            if ex.status_code == HTTPStatus.CONFLICT:
                raise ControlConflict() from ex
            raise EngineUnavailable() from ex
        except (
            docker.errors.DockerException,
            RequestException,
            OSError,
            KeyError,
            ValueError,
        ) as ex:
            if isinstance(ex.__cause__, ControlTimeout):
                raise ControlTimeout() from ex
            raise EngineUnavailable() from ex

    def _container(self, client):
        """
        基于 container_name 获取对应容器
        """
        name = self.container_name
        try:
            container = client.containers.get(name)
        except docker.errors.NotFound:
            return None
        if container.name != name:
            raise ControlConflict()
        return container

    def exit_info(self):
        state = self._state()
        if state.name not in ("exited", "dead"):
            return None
        attrs = state.container.attrs["State"]
        return (
            attrs.get("FinishedAt"),
            bool(attrs.get("OOMKilled") or attrs.get("ExitCode")),
        )

    def _state(self, client=None) -> ContainerState:
        if client is None:
            with self._client(timeout=self.engine_timeout) as session:
                return ContainerState(self._container(session))
        return ContainerState(self._container(client))

    def validate(self) -> ContainerState:
        """预检查时仅在准确名称不存在时创建，已有实例沿用原配置。"""
        with self._client(timeout=self.engine_timeout) as client:
            state = self._state(client)
            if state.container is not None:
                return state
            try:
                with maintenance_lock(self.workspace, shared=True):
                    image = self._image(client)
                    try:
                        container = client.containers.create(
                            image.id, **self._create_options()
                        )
                    except docker.errors.APIError as ex:
                        if ex.status_code != HTTPStatus.CONFLICT:
                            raise
                        # 另一 worker 可能刚创建了同名实例，只重新读取，不重试创建。
                        container = self._container(client)
                        if container is None:
                            raise ControlConflict() from ex
                    if container.name != self.container_name:
                        raise ControlConflict()
                    return ContainerState(container)
            except portalocker.LockException as ex:
                raise ControlConflict("存档维护中，暂时无法创建服务") from ex

    @staticmethod
    def _submission(
        state: ContainerState,
        *,
        accepted=False,
        message,
        state_override=None,
        in_progress=None,
    ) -> dict:
        return {
            "accepted": accepted,
            "in_progress": (
                accepted or state.in_progress if in_progress is None else in_progress
            ),
            "state": state_override or state.name,
            "message": message,
        }

    def _running_phase(self, state):
        return running_phase(
            self.workspace, state.container.attrs["State"].get("StartedAt")
        )

    def status(self):
        active = active_operation(self.workspace)
        if active:
            running = False
            try:
                running = self._state().running
            except ControlError:
                pass
            return {
                "state": "restoring",
                "running": running,
                "ready": False,
                "checked_at": _now(),
                "message": "服务正在恢复",
            }
        state = self._state()
        if state.running:
            phase = self._running_phase(state)
            ready = phase == "started"
            message = {
                "started": "服务已经启动",
                "starting": "服务正在启动",
                "stopping": "服务正在停止",
                "unavailable": "服务状态异常",
            }[phase]
        elif state.name == "removing":
            ready, phase, message = False, "stopping", "服务正在停止"
        elif state.name == "restarting":
            ready, phase, message = False, "restarting", "服务正在重启"
        elif state.name in ("absent", "created", "exited"):
            ready, phase, message = False, "stopped", "服务已经停止"
        else:
            ready, phase, message = False, "unavailable", "服务状态异常"
        return {
            "state": phase,
            "running": state.running,
            "ready": ready,
            "checked_at": _now(),
            "message": message,
        }

    def info(self):
        started = perf_counter()
        healthy, message = False, "ok"
        try:
            with self._client(timeout=self.engine_timeout) as client:
                client.info()
                healthy = True
        except ControlError as ex:
            message = str(ex) or type(ex).__doc__
        return {
            "healthy": healthy,
            "elapsed_ms": round((perf_counter() - started) * 1000, 3),
            "message": message,
        }

    def start(self):
        state = self.validate()
        if state.running:
            phase = self._running_phase(state)
            if phase == "stopping":
                return self._submission(
                    state,
                    message="服务正在停止",
                    state_override=phase,
                    in_progress=True,
                )
            if phase == "unavailable":
                raise ControlConflict("服务状态暂时无法确认")
            if phase == "started":
                return self._submission(
                    state, message="服务已经启动", state_override="started"
                )
            return self._submission(
                state,
                message="服务正在启动",
                state_override="starting",
                in_progress=True,
            )
        if state.name in ("created", "exited"):
            self._submit_with_maintenance_lock(self._run_start)
            return self._submission(
                state,
                accepted=True,
                message="正在启动服务",
                state_override="stopped",
            )
        if state.name == "removing":
            return self._submission(
                state, message="服务正在停止", state_override="stopping"
            )
        if state.name == "restarting":
            return self._submission(
                state,
                message="服务正在重启",
                state_override="restarting",
                in_progress=True,
            )
        raise ControlConflict("服务状态异常，无法启动")

    def stop(self):
        state = self._state()
        if state.running or state.name == "restarting":
            phase = self._running_phase(state) if state.running else "restarting"
            if phase == "stopping":
                return self._submission(
                    state,
                    message="服务正在停止",
                    state_override=phase,
                    in_progress=True,
                )
            ready = phase == "started"
            self._submit_with_maintenance_lock(self._run_stop, check_restore=False)
            return self._submission(
                state,
                accepted=True,
                message="正在停止服务" if ready else "服务正在停止",
                state_override="started" if ready else "stopping",
            )
        if state.name == "removing":
            return self._submission(
                state, message="服务正在停止", state_override="stopping"
            )
        if state.name in ("absent", "created", "exited"):
            return self._submission(
                state, message="服务已经停止", state_override="stopped"
            )
        raise ControlConflict("服务状态异常，无法停止")

    def restart(self):
        state = self.validate()
        if state.name == "removing":
            return self._submission(
                state, message="服务正在停止", state_override="stopping"
            )
        if state.name == "restarting":
            return self._submission(
                state,
                message="服务正在重启",
                state_override="restarting",
                in_progress=True,
            )
        if state.name in ("created", "exited"):
            self._submit_with_maintenance_lock(self._run_restart)
            return self._submission(
                state,
                accepted=True,
                message="正在启动服务",
                state_override="stopped",
            )
        if state.running:
            phase = self._running_phase(state)
            if phase == "stopping":
                return self._submission(
                    state,
                    message="服务正在停止",
                    state_override=phase,
                    in_progress=True,
                )
            if phase == "unavailable":
                raise ControlConflict("服务状态暂时无法确认")
            self._submit_with_maintenance_lock(self._run_restart)
            return self._submission(
                state, accepted=True, message="正在重启服务", state_override=phase
            )
        raise ControlConflict("服务状态异常，无法重启")

    def cleanup(self):
        with self.maintenance_window():
            self._check_snapshot()
            try:
                if unsafe_restore(self.workspace) or active_operation(self.workspace):
                    raise ControlConflict("存档维护未完成，暂不能清理服务资源")
            except sqlite3.Error as ex:
                raise ControlConflict("存档状态无法确认，暂不能清理服务资源") from ex
            if has_pending_start(self.workspace):
                raise ControlConflict("服务启动结果未确认，暂不能清理服务资源")
            with self._client(timeout=self.engine_timeout) as client:
                state = self._state(client)
                if state.container is not None:
                    if state.name not in ("created", "exited"):
                        raise ControlConflict("服务尚未停止，无法清理资源")
                    try:
                        state.container.remove(force=False, v=False)
                    except docker.errors.NotFound:
                        pass
                    else:
                        return {"removed": True, "message": "服务资源已清理"}
                return {"removed": False, "message": "无需清理服务资源"}

    def stop_for_maintenance(self):
        state = self._state()
        if state.name in ("absent", "created", "exited"):
            return
        if not state.running and state.name != "restarting":
            raise ControlConflict("服务状态异常，无法停止")
        result = self._run_stop()
        if result["status"] != "succeeded":
            raise ControlConflict("服务停止未完成")
        state = self._state()
        if state.name not in ("absent", "created", "exited"):
            raise ControlConflict("服务停止未完成")

    def start_for_maintenance(self):
        result = self._run_start()
        if result["status"] != "succeeded":
            raise ControlConflict("服务启动未完成")
        try:
            with Timeout(self.control_timeout, ControlTimeout()):
                while True:
                    state = self._state()
                    if state.running and self._running_phase(state) == "started":
                        return
                    if state.name in ("paused", "dead"):
                        raise ControlConflict("服务状态异常，启动失败")
                    gevent.sleep(0.5)
        except Timeout as ex:
            raise ControlTimeout() from ex

    def maintenance_service_state(self):
        state = self._state()
        if state.running:
            return self._running_phase(state)
        if state.name == "removing":
            return "stopping"
        if state.name == "restarting":
            return "restarting"
        if state.name in ("absent", "created", "exited"):
            return "stopped"
        return "unavailable"

    def _submit_with_maintenance_lock(self, run, *, check_restore=True):
        lock = maintenance_lock(self.workspace, shared=True)

        def guarded():
            try:
                return run()
            finally:
                lock.release()

        try:
            lock.acquire()
            self._check_snapshot()
            if check_restore and unsafe_restore(self.workspace):
                raise ControlConflict("存档切换未确认，禁止启动服务")
            self.task = gevent.spawn(guarded)
        except (portalocker.LockException, sqlite3.Error, OSError) as ex:
            lock.release()
            raise ControlConflict(
                "存档维护中或状态无法确认，暂时无法执行此操作"
            ) from ex
        except BaseException:
            lock.release()
            raise

    @contextmanager
    def maintenance_window(self, *, shared=False):
        """共享操作可并行执行，恢复等独占操作须等待共享操作结束后再提交。"""
        try:
            with maintenance_lock(self.workspace, shared=shared):
                yield
        except portalocker.exceptions.AlreadyLocked as ex:
            raise ControlConflict("服务生命周期正在维护，请稍后再试") from ex
        except (portalocker.LockException, OSError) as ex:
            raise ControlConflict("服务生命周期状态无法确认") from ex

    def _run_start(self):
        written = False
        try:
            with self._client(timeout=self.control_timeout) as client:
                state = self._state(client)
                if state.in_progress:
                    log.info("服务正在停止，忽略启动命令")
                    return {
                        "status": "in_progress",
                        "message": "服务正在停止，启动未执行",
                    }
                if state.running:
                    return {"status": "succeeded"}
                if state.name not in ("created", "exited"):
                    raise ControlConflict("服务状态异常，无法启动")
                state.validate()
                written = True
                self._start_container(state.container)
            log.info("启动命令执行完成")
            return {"status": "succeeded"}
        except Exception as ex:
            return self._operation_failed("启动", ex, written)

    def _run_stop(self):
        written = False
        try:
            self._check_snapshot()
            with self._client(timeout=self.control_timeout) as client:
                state = self._state(client)
                if state.in_progress:
                    log.info("服务正在停止，忽略停止命令")
                    return {"status": "in_progress", "message": "服务正在停止"}
                if state.name in ("absent", "created", "exited"):
                    return {"status": "succeeded"}
                state.validate()
                written = True
                try:
                    state.container.stop()
                except docker.errors.NotFound:
                    log.info("服务不存在，忽略停止命令")
            log.info("停止命令执行完成")
            return {"status": "succeeded"}
        except Exception as ex:
            return self._operation_failed("停止", ex, written)

    def _run_restart(self):
        written = False
        try:
            self._check_snapshot()
            with self._client(timeout=self.control_timeout) as client:
                state = self._state(client)
                if state.in_progress:
                    log.info("服务正在停止，忽略重启命令")
                    return {
                        "status": "in_progress",
                        "message": "服务正在停止，重启未执行",
                    }
                state.validate()
                written = True
                if state.running or state.name == "restarting":
                    try:
                        state.container.stop()
                    except docker.errors.NotFound as ex:
                        raise ControlConflict("服务不存在，重启未执行") from ex
                self._start_container(state.container)
            log.info("重启命令执行完成")
            return {"status": "succeeded"}
        except Exception as ex:
            return self._operation_failed("重启", ex, written)

    def _start_container(self, container):
        # 请求已发出后即使 worker 退出，服务仍有可能启动。仅阻止存档切换。
        pending = self.workspace / f"start-{uuid4().hex}.pending"
        pending.touch(exist_ok=False)
        try:
            container.start()
        except docker.errors.APIError as ex:
            if ex.status_code < 500:
                pending.unlink()
            if isinstance(ex, docker.errors.NotFound):
                raise ControlConflict("服务不存在，启动失败") from ex
            raise
        else:
            pending.unlink()

    def _operation_failed(self, action: str, ex, is_control_api: bool):
        error = ex if isinstance(ex, ControlError) else EngineUnavailable()
        if is_control_api and isinstance(error, (EngineUnavailable, ControlTimeout)):
            error = ControlUncertain()
        # 日志只记录安全的业务错误，不输出 SDK 原始异常或容器环境。
        log.error(
            "%s命令执行失败: %s: %s",
            action,
            type(error).__name__,
            str(error) or type(error).__doc__,
        )
        return {
            "status": "uncertain" if isinstance(error, ControlUncertain) else "failed",
            "error": type(error).__name__,
        }

    def _image(self, client):
        try:
            image = client.images.get(self.driver_config["container"]["image"])
        except docker.errors.ImageNotFound as ex:
            raise TargetNotFound() from ex
        signal = image.attrs.get("Config", {}).get("StopSignal") or "SIGTERM"
        if signal not in _SAFE_STOP_SIGNALS:
            raise ControlConflict()
        return image

    def _create_options(self):
        options = self.driver_config["container"]
        jvm = options["jvm"]
        entrypoint = ["java"]
        proxy = options["proxychains"]
        if proxy:
            binary = "proxychains4" if proxy is True else proxy
            entrypoint = [binary, "-f", "/etc/proxychains.conf", "java"]
        result = {
            "name": self.container_name,
            "entrypoint": entrypoint,
            "command": [
                f"-Xms{jvm['xms']}",
                f"-Xmx{jvm['xmx']}",
                "-Dfml.readTimeout=180",
                "@java9args.txt",
                "-jar",
                "lwjgl3ify-forgePatches.jar",
                "nogui",
            ],
            "network_mode": options["network_mode"],
            "ports": port_bindings(options["ports"]),
            "volumes": options["volumes"],
            "environment": options["environment"],
            "auto_remove": False,
        }
        for key in (
            "working_dir",
            "user",
            "hostname",
            "mem_limit",
            "mem_reservation",
            "shm_size",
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
        return result
