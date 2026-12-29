"""从根目录配置加载，环境变量覆盖文件，停用模块不校验业务字段。"""

import ipaddress
import json
import os
import re
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from marshmallow import (
    RAISE,
    Schema,
    ValidationError,
    fields,
    validate,
    validates_schema,
)

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config.yaml"


class ConfigError(ValueError):
    """无法加载配置或配置不符合约束。"""


def _not_blank(value):
    if not value.strip():
        raise ValidationError("不能为空或仅包含空白")


class _EnabledSchema(Schema):
    enabled = fields.Boolean(load_default=True)


class _DocsSchema(_EnabledSchema):
    host = fields.String(validate=validate.Regexp(r"\A\S+\Z"))
    port = fields.Integer(strict=True, validate=validate.Range(min=1, max=65535))


def docs_address(settings):
    docs = settings["docs"]
    if docs["enabled"]:
        main = settings["host"], settings["port"]
        address = docs.get("host", main[0]), docs.get("port", main[1])
        if address != main:
            return address
    return None


class _AppSchema(Schema):
    kernel_host = fields.String(
        validate=validate.Regexp(r"\A[a-zA-Z0-9][a-zA-Z0-9.-]*\Z")
    )
    docs = fields.Nested(_DocsSchema, required=True)
    name = fields.String(required=True, validate=_not_blank)
    host = fields.String(required=True, validate=validate.Regexp(r"\A\S+\Z"))
    port = fields.Integer(
        required=True, strict=True, validate=validate.Range(min=1, max=65535)
    )


def port_bindings(values):
    """受限 Compose 短格式：HOST:CONTAINER 或 IPv4:HOST:CONTAINER[/协议]。"""
    result = {}
    for value in values:
        match = re.fullmatch(
            r"(?:(\d+\.\d+\.\d+\.\d+):)?(\d+):(\d+)(?:/(tcp|udp))?", value
        )
        if not match:
            raise ValidationError(
                "ports 须为 HOST:CONTAINER 或 IPv4:HOST:CONTAINER[/tcp|udp]"
            )
        address, published, target, protocol = match.groups()
        if address:
            try:
                ipaddress.IPv4Address(address)
            except ValueError as ex:
                raise ValidationError("ports 的 IPv4 地址无效") from ex
        if not all(1 <= int(port) <= 65535 for port in (published, target)):
            raise ValidationError("ports 端口范围为 1 至 65535")
        key = f"{int(target)}/{protocol or 'tcp'}"
        result.setdefault(key, []).append((address or "0.0.0.0", int(published)))
    return result


def _volumes(values):
    targets = set()
    for value in values:
        parts = value.split(":")
        if len(parts) not in (2, 3):
            raise ValidationError("volumes 须为 SOURCE:/TARGET[:ro|rw]")
        source, target = parts[:2]
        if (
            not (
                source.startswith("/")
                or re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", source)
            )
            or not target.startswith("/")
            or target == "/"
            or target in targets
            or "\x00" in value
            or (len(parts) == 3 and parts[2] not in ("ro", "rw"))
        ):
            raise ValidationError(
                "volumes 需使用 Engine 主机绝对路径或具名卷、唯一绝对目标和 ro/rw"
            )
        targets.add(target)


class _ProxyChains(fields.Field):
    def _deserialize(self, value, attr, data, **kwargs):
        if isinstance(value, bool):
            return value
        if (
            not isinstance(value, str)
            or value.lower() in {"true", "false", "null", "0", "1"}
            or not re.fullmatch(
                r"(?:/(?:[a-zA-Z0-9_.+-]+/)*)?[a-zA-Z0-9_][a-zA-Z0-9_.+-]*", value
            )
            or any(part in {".", ".."} for part in value.split("/"))
        ):
            raise ValidationError("须为布尔值、可执行文件名或容器内绝对路径")
        return value


class _ContainerUser(fields.String):
    def _deserialize(self, value, attr, data, **kwargs):
        if type(value) is int and value >= 0:
            value = str(value)
        return super()._deserialize(value, attr, data, **kwargs)


class _MemorySize(fields.Field):
    """容量在配置阶段归一为字节，避免 SDK 到创建时才报错。"""

    def _deserialize(self, value, attr, data, **kwargs):
        if type(value) is int:
            size = value
        elif isinstance(value, str):
            match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(b|[kmg]b?)?", value, re.I)
            if match is None:
                raise ValidationError("须为字节整数或带 b/k/m/g 单位的容量")
            unit = (match[2] or "b")[0].lower()
            size = Decimal(match[1]) * 1024 ** "bkmg".index(unit)
        else:
            raise ValidationError("须为字节整数或容量字符串")
        if size < 0 or size > 2**63 - 1 or size != int(size):
            raise ValidationError("容量须为有效的非负整数字节数")
        return int(size)


def _working_dir(value):
    if not value.startswith("/") or "\x00" in value:
        raise ValidationError("working_dir 须为容器内绝对 POSIX 路径")


def _ip_address(value):
    try:
        ipaddress.ip_address(value)
    except ValueError as ex:
        raise ValidationError("须为 IPv4 或 IPv6 地址") from ex


def _extra_host(value):
    if value != "host-gateway":
        _ip_address(value)


def _cpu_count(value):
    nano_cpus = value * 1_000_000_000
    if not 0 <= nano_cpus <= 2**63 - 1 or nano_cpus != int(nano_cpus):
        raise ValidationError("cpus 须为非负数，最多九位小数且不超出 Docker 范围")


def _restart(value):
    match = re.fullmatch(r"(no|always|unless-stopped|on-failure)(?::([0-9]+))?", value)
    if not match or (
        match[2] is not None
        and (
            match[1] != "on-failure" or len(match[2]) > 10 or int(match[2]) > 2**31 - 1
        )
    ):
        raise ValidationError("restart 须为 no/always/unless-stopped/on-failure[:次数]")


CONTAINER_NAME_PATTERN = r"[a-zA-Z0-9][a-zA-Z0-9_.-]*"


class _JvmSchema(Schema):
    xms = fields.String(
        load_default="12G", validate=validate.Regexp(r"\A[1-9][0-9]{0,15}[kKmMgG]\Z")
    )
    xmx = fields.String(
        load_default="12G", validate=validate.Regexp(r"\A[1-9][0-9]{0,15}[kKmMgG]\Z")
    )

    @validates_schema
    def validate_heap(self, data, **kwargs):
        size = _MemorySize()
        if size.deserialize(data["xms"]) > size.deserialize(data["xmx"]):
            raise ValidationError("jvm.xms 不能超过 jvm.xmx")


class _ContainerSchema(Schema):
    jvm = fields.Nested(_JvmSchema, required=True)
    proxychains = _ProxyChains(load_default=False)
    image = fields.String(required=True, validate=validate.Regexp(r"\A\S+\Z"))
    container_name = fields.String(
        load_default=None,
        allow_none=True,
        validate=validate.Regexp(rf"\A(?:{CONTAINER_NAME_PATTERN})?\Z"),
    )
    network_mode = fields.String(
        load_default="bridge", validate=validate.OneOf(["bridge", "host", "none"])
    )
    ports = fields.List(fields.String(), load_default=list, validate=port_bindings)
    volumes = fields.List(fields.String(), load_default=list, validate=_volumes)
    environment = fields.Dict(
        keys=fields.String(validate=validate.Regexp(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")),
        values=fields.String(),
        load_default=dict,
    )

    working_dir = fields.String(allow_none=True, validate=_working_dir)
    user = _ContainerUser(
        allow_none=True, validate=validate.Regexp(r"\A[^\s:\x00]+(?::[^\s:\x00]+)?\Z")
    )
    hostname = fields.String(
        allow_none=True, validate=validate.Regexp(r"\A[a-zA-Z0-9][a-zA-Z0-9_.-]*\Z")
    )
    mem_limit = _MemorySize(allow_none=True)
    mem_reservation = _MemorySize(allow_none=True)
    shm_size = _MemorySize(allow_none=True)
    cpus = fields.Decimal(allow_none=True, validate=_cpu_count)
    dns = fields.List(fields.String(validate=_ip_address), allow_none=True)
    extra_hosts = fields.Dict(
        keys=fields.String(validate=validate.Regexp(r"\A[a-zA-Z0-9][a-zA-Z0-9_.-]*\Z")),
        values=fields.String(validate=_extra_host),
        allow_none=True,
    )
    restart = fields.String(allow_none=True, validate=_restart)

    @validates_schema
    def validate_memory(self, data, **kwargs):
        limit, reservation = data.get("mem_limit"), data.get("mem_reservation")
        if limit and reservation is not None and reservation > limit:
            raise ValidationError("mem_reservation 不能超过 mem_limit")

    @validates_schema
    def validate_network(self, data, **kwargs):
        if data["ports"] and data["network_mode"] != "bridge":
            raise ValidationError("只有 bridge 网络可配置 ports")


class _EngineSchema(Schema):
    url = fields.String(load_default="unix:///var/run/docker.sock")
    cert_dir = fields.String(load_default="")
    timeout = fields.Integer(
        load_default=5, strict=True, validate=validate.Range(min=1)
    )

    @validates_schema
    def validate_url(self, data, **kwargs):
        url = data["url"]
        try:
            parts = urlsplit(url)
            if parts.query or parts.fragment or any(c.isspace() for c in url):
                raise ValueError
            if (
                url.startswith("unix:///")
                and not parts.netloc
                and parts.path != "/"
                and not data["cert_dir"]
            ):
                return
            if (
                url.startswith("https://")
                and parts.hostname
                and parts.port
                and parts.username is None
                and not parts.path
                and Path(data["cert_dir"]).is_absolute()
            ):
                return
        except ValueError:
            pass
        raise ValidationError(
            "Docker 需要 Unix socket 或 HTTPS 主机、端口及绝对证书目录"
        )


class _DockerConfigSchema(Schema):
    engine = fields.Nested(_EngineSchema, required=True)
    container = fields.Nested(_ContainerSchema, required=True)


class _DriverSchema(Schema):
    type = fields.String(load_default="docker", validate=validate.OneOf(["docker"]))
    config = fields.Nested(_DockerConfigSchema, required=True)


class _ServerSchema(Schema):
    driver = fields.Nested(_DriverSchema, required=True)
    timeout = fields.Integer(
        load_default=120, strict=True, validate=validate.Range(min=1)
    )


def _server_dir(value):
    if value and ("\x00" in value or not Path(value).is_absolute()):
        raise ValidationError("server_dir 须为本机绝对路径或空字符串")


class _SnapshotSchema(Schema):
    create_timeout = fields.Integer(
        strict=True, load_default=600, validate=validate.Range(min=1)
    )
    max_concurrent = fields.Integer(
        strict=True, load_default=1, validate=validate.Range(min=1)
    )
    server_dir = fields.String(load_default="", validate=_server_dir)
    max_pre_restore = fields.Integer(
        load_default=5, strict=True, validate=validate.Range(min=1)
    )


class _RconSchema(Schema):
    host = fields.String(load_default="127.0.0.1", validate=validate.Regexp(r"\A\S+\Z"))
    port = fields.Integer(
        load_default=25575, strict=True, validate=validate.Range(min=1, max=65535)
    )
    password = fields.String(required=True, validate=_not_blank)
    timeout = fields.Integer(
        load_default=5, strict=True, validate=validate.Range(min=1)
    )


class _GtnhSchema(_EnabledSchema):
    server = fields.Dict(required=True)
    snapshot = fields.Nested(_SnapshotSchema, required=True)
    rcon = fields.Nested(_RconSchema, required=True, unknown=RAISE)


class _ConfigSchema(Schema):
    app = fields.Nested(_AppSchema, required=True)
    gtnh = fields.Nested(_GtnhSchema, required=True)
    health_check = fields.Nested(_EnabledSchema, required=True)


def _load_enabled(settings, path, env_name):
    value = settings.get("enabled", True)
    if env_name in os.environ:
        value = os.environ[env_name].lower()
        if value not in ("true", "false"):
            raise ConfigError(f"{env_name} 必须是 true 或 false")
        value = value == "true"
    if not isinstance(value, bool):
        raise ConfigError(f"{path}.enabled 必须为布尔值")
    return value


def _mapping(parent, key, path):
    value = parent.setdefault(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{path} 必须为映射")
    return value


def _override(settings, fields_, prefix, *, integers=(), structured=()):
    for field in fields_:
        name = f"{prefix}_{field.upper()}"
        if name not in os.environ:
            continue
        value = os.environ[name]
        try:
            if field in integers:
                value = int(value, 10)
            elif field in structured:
                value = json.loads(value)
        except (ValueError, TypeError) as ex:
            raise ConfigError(f"{name} 格式无效") from ex
        settings[field] = value


def _load_server(settings):
    if not isinstance(settings, dict):
        raise ConfigError("gtnh.server 必须为映射")
    _override(settings, ("timeout",), "GTNH_SERVER", integers=("timeout",))
    driver = _mapping(settings, "driver", "gtnh.server.driver")
    _override(driver, ("type",), "GTNH_SERVER_DRIVER")
    options = _mapping(driver, "config", "gtnh.server.driver.config")
    engine = _mapping(options, "engine", "gtnh.server.driver.config.engine")
    container = _mapping(options, "container", "gtnh.server.driver.config.container")
    prefix = "GTNH_SERVER_DRIVER_CONFIG_"
    jvm = _mapping(container, "jvm", "gtnh.server.driver.config.container.jvm")
    _override(jvm, ("xms", "xmx"), prefix + "CONTAINER_JVM")
    _override(
        engine, ("url", "cert_dir", "timeout"), prefix + "ENGINE", integers=("timeout",)
    )
    _override(
        container,
        (
            "image",
            "container_name",
            "network_mode",
            "working_dir",
            "user",
            "hostname",
            "mem_limit",
            "mem_reservation",
            "shm_size",
            "restart",
            "cpus",
        ),
        prefix + "CONTAINER",
    )
    _override(
        container,
        (
            "ports",
            "volumes",
            "environment",
            "dns",
            "extra_hosts",
        ),
        prefix + "CONTAINER",
        structured=(
            "ports",
            "volumes",
            "environment",
            "dns",
            "extra_hosts",
        ),
    )
    proxy = os.getenv(prefix + "CONTAINER_PROXYCHAINS")
    if proxy is not None:
        container["proxychains"] = {"true": True, "false": False}.get(
            proxy.lower(), proxy
        )
    return _ServerSchema().load(settings)


def load_config():
    """环境变量 > 文件；关闭模块跳过业务校验，修改配置需重启应用。"""
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as ex:
        raise ConfigError(f"无法读取或解析配置文件：{CONFIG_PATH}") from ex
    if not isinstance(data, dict):
        raise ConfigError("config.yaml 顶层必须为映射")
    disabled = {}
    for section in ("app", "gtnh", "health_check"):
        settings = _mapping(data, section, section)
        if section != "app":
            settings["enabled"] = _load_enabled(
                settings, section, f"{section.upper()}_ENABLED"
            )
            if (
                section == "gtnh"
                and settings["enabled"]
                and data["app"].get("kernel_host")
            ):
                disabled[section] = {"enabled": True}
                del data[section]
                continue
            if not settings["enabled"]:
                disabled[section] = {"enabled": False}
                del data[section]
                continue
        if section == "app":
            if "APP_WORKER_HOST" in os.environ or "worker_host" in settings:
                raise ConfigError(
                    "请将 APP_WORKER_HOST 改为 APP_KERNEL_HOST，"
                    "app.worker_host 改为 app.kernel_host"
                )
            _override(
                settings,
                ("name", "host", "port", "kernel_host"),
                "APP",
                integers=("port",),
            )
    docs = _mapping(data["app"], "docs", "app.docs")
    _override(docs, ("host", "port"), "APP_DOCS", integers=("port",))
    docs["enabled"] = _load_enabled(docs, "app.docs", "APP_DOCS_ENABLED")
    try:
        if "gtnh" in data:
            rcon = _mapping(data["gtnh"], "rcon", "gtnh.rcon")
            _override(
                rcon,
                ("host", "port", "password", "timeout"),
                "GTNH_RCON",
                integers=("port", "timeout"),
            )
            gtnh = data["gtnh"]
            if "control" in gtnh or any(
                k.startswith("GTNH_CONTROL_") for k in os.environ
            ):
                raise ConfigError(
                    "请将 gtnh.control 和 GTNH_CONTROL_* "
                    "迁移至 gtnh.server 和 GTNH_SERVER_*"
                )
            if "backup" in gtnh:
                if "snapshot" in gtnh:
                    raise ConfigError("gtnh.backup 和 gtnh.snapshot 不能同时配置")
                gtnh["snapshot"] = gtnh.pop("backup")
            snapshot = _mapping(gtnh, "snapshot", "gtnh.snapshot")
            if "max_rollback_points" in snapshot:
                if "max_pre_restore" in snapshot:
                    raise ConfigError("快照保留数量重复配置")
                snapshot["max_pre_restore"] = snapshot.pop("max_rollback_points")
            for key in ("server_dir", "max_concurrent", "max_pre_restore"):
                old_key = "max_rollback_points" if key == "max_pre_restore" else key
                if "GTNH_SNAPSHOT_" + key.upper() not in os.environ:
                    legacy = {}
                    _override(
                        legacy,
                        (old_key,),
                        "GTNH_BACKUP",
                        integers=("max_rollback_points", "max_concurrent"),
                    )
                    if old_key in legacy:
                        snapshot[key] = legacy[old_key]
            _override(
                snapshot,
                ("server_dir", "max_pre_restore", "max_concurrent", "create_timeout"),
                "GTNH_SNAPSHOT",
                integers=("max_pre_restore", "max_concurrent", "create_timeout"),
            )
            gtnh["server"] = _load_server(gtnh.get("server", {}))
        return _ConfigSchema(exclude=tuple(disabled)).load(data) | disabled
    except ValidationError as ex:
        raise ConfigError(f"合并后的应用配置无效：{ex.messages}") from ex
