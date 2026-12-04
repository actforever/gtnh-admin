"""从根目录配置加载，环境变量覆盖文件，停用模块不校验业务字段。"""

import ipaddress
import json
import os
import re
import shlex
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from marshmallow import Schema, ValidationError, fields, validate, validates_schema

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config.yaml"


class ConfigError(ValueError):
    """无法加载配置或配置不符合约束。"""


def _not_blank(value):
    if not value.strip():
        raise ValidationError("不能为空或仅包含空白")


class _EnabledSchema(Schema):
    enabled = fields.Boolean(load_default=True)


class _AppSchema(Schema):
    docs = fields.Nested(_EnabledSchema, required=True)
    name = fields.String(required=True, validate=_not_blank)
    host = fields.String(required=True, validate=validate.Regexp(r"\A\S+\Z"))
    port = fields.Integer(
        required=True, strict=True, validate=validate.Range(min=1, max=65535)
    )


class _Command(fields.Field):
    def _deserialize(self, value, attr, data, **kwargs):
        if isinstance(value, str):
            try:
                shlex.split(value)
            except ValueError as exc:
                raise ValidationError("命令引号未闭合") from exc
            return value
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return value
        raise ValidationError("须为字符串或字符串数组")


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
            except ValueError as exc:
                raise ValidationError("ports 的 IPv4 地址无效") from exc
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


class _ContainerSchema(Schema):
    image = fields.String(required=True, validate=validate.Regexp(r"\A\S+\Z"))
    container_name = fields.String(
        required=True, validate=validate.Regexp(r"\A[a-zA-Z0-9][a-zA-Z0-9_.-]*\Z")
    )
    command = _Command(load_default=None, allow_none=True)
    entrypoint = _Command(load_default=None, allow_none=True)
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


class _ControlSchema(_EnabledSchema):
    driver = fields.Nested(_DriverSchema, required=True)
    timeout = fields.Integer(
        load_default=120, strict=True, validate=validate.Range(min=1)
    )


class _GtnhSchema(_EnabledSchema):
    control = fields.Dict(required=True)


class _RconSchema(_EnabledSchema):
    host = fields.String(load_default="127.0.0.1", validate=validate.Regexp(r"\A\S+\Z"))
    port = fields.Integer(
        load_default=25575, strict=True, validate=validate.Range(min=1, max=65535)
    )
    password = fields.String(load_default="")
    timeout = fields.Integer(
        load_default=5, strict=True, validate=validate.Range(min=1)
    )


class _ConfigSchema(Schema):
    app = fields.Nested(_AppSchema, required=True)
    gtnh = fields.Nested(_GtnhSchema, required=True)
    rcon = fields.Nested(_RconSchema, required=True)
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
        except (ValueError, TypeError) as exc:
            raise ConfigError(f"{name} 格式无效") from exc
        settings[field] = value


def _load_control(settings):
    if not isinstance(settings, dict):
        raise ConfigError("gtnh.control 必须为映射")
    settings.setdefault("enabled", False)
    if not _load_enabled(settings, "gtnh.control", "GTNH_CONTROL_ENABLED"):
        return {"enabled": False}
    settings["enabled"] = True
    _override(settings, ("timeout",), "GTNH_CONTROL", integers=("timeout",))
    driver = _mapping(settings, "driver", "gtnh.control.driver")
    _override(driver, ("type",), "GTNH_CONTROL_DRIVER")
    options = _mapping(driver, "config", "gtnh.control.driver.config")
    engine = _mapping(options, "engine", "gtnh.control.driver.config.engine")
    container = _mapping(options, "container", "gtnh.control.driver.config.container")
    prefix = "GTNH_CONTROL_DRIVER_CONFIG_"
    _override(
        engine, ("url", "cert_dir", "timeout"), prefix + "ENGINE", integers=("timeout",)
    )
    _override(
        container, ("image", "container_name", "network_mode"), prefix + "CONTAINER"
    )
    _override(
        container,
        ("command", "entrypoint", "ports", "volumes", "environment"),
        prefix + "CONTAINER",
        structured=("command", "entrypoint", "ports", "volumes", "environment"),
    )
    return _ControlSchema().load(settings)


def load_config():
    """环境变量 > 文件；关闭模块跳过业务校验，修改配置需重启应用。"""
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"无法读取或解析配置文件：{CONFIG_PATH}") from exc
    if not isinstance(data, dict):
        raise ConfigError("config.yaml 顶层必须为映射")
    disabled = {}
    for section in ("app", "gtnh", "rcon", "health_check"):
        settings = _mapping(data, section, section)
        if section != "app":
            settings["enabled"] = _load_enabled(
                settings, section, f"{section.upper()}_ENABLED"
            )
            if not settings["enabled"]:
                disabled[section] = {"enabled": False}
                del data[section]
                continue
        if section == "app":
            _override(settings, ("name", "host", "port"), "APP", integers=("port",))
        elif section == "rcon":
            _override(
                settings,
                ("host", "port", "password", "timeout"),
                "RCON",
                integers=("port", "timeout"),
            )
    docs = _mapping(data["app"], "docs", "app.docs")
    docs["enabled"] = _load_enabled(docs, "app.docs", "APP_DOCS_ENABLED")
    try:
        if "gtnh" in data:
            data["gtnh"]["control"] = _load_control(data["gtnh"].get("control", {}))
        return _ConfigSchema(exclude=tuple(disabled)).load(data) | disabled
    except ValidationError as exc:
        raise ConfigError(f"合并后的应用配置无效：{exc.messages}") from exc
