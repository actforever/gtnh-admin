"""加载项目根目录配置，并按环境变量 > config.yaml 的优先级合并。"""

import os
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from marshmallow import Schema, ValidationError, fields, validate

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config.yaml"


class ConfigError(ValueError):
    """配置文件无法加载，或合并环境变量后的配置校验失败。"""


def _not_blank(value: str) -> None:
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


class _ControlSchema(_EnabledSchema):
    driver = fields.String(load_default="docker", validate=validate.OneOf(["docker"]))
    container_name = fields.String(
        required=True, validate=validate.Regexp(r"\A[a-zA-Z0-9][a-zA-Z0-9_.-]*\Z")
    )
    engine_url = fields.String(load_default="unix:///var/run/docker.sock")
    cert_dir = fields.String(load_default="")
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


def _load_enabled(settings: dict, path: str, env_name: str) -> bool:
    value = settings.get("enabled", True)
    if env_name in os.environ:
        value = os.environ[env_name].lower()
        if value not in ("true", "false"):
            raise ConfigError(f"{env_name} 必须是 true 或 false")
        value = value == "true"
    if not isinstance(value, bool):
        raise ConfigError(f"{path}.enabled 必须为布尔值")
    return value


def _load_control(settings: dict) -> dict:
    """生命周期控制需显式开启，老配置只注册 RCON。"""
    if not isinstance(settings, dict):
        raise ConfigError("gtnh.control 必须为映射")
    settings.setdefault("enabled", False)
    if not _load_enabled(settings, "gtnh.control", "GTNH_CONTROL_ENABLED"):
        return {"enabled": False}
    settings["enabled"] = True
    for field in ("driver", "engine_url", "container_name", "cert_dir", "timeout"):
        env_name = "GTNH_CONTROL_" + field.upper()
        if env_name in os.environ:
            settings[field] = os.environ[env_name]
            if field == "timeout":
                try:
                    settings[field] = int(settings[field], 10)
                except ValueError as exc:
                    raise ConfigError(f"{env_name} 必须为整数") from exc
    control = _ControlSchema().load(settings)
    url = control["engine_url"]
    try:
        parts = urlsplit(url)
        if parts.query or parts.fragment or any(c.isspace() for c in url):
            raise ValueError
        if url.startswith("unix:///") and parts.path != "/" and not control["cert_dir"]:
            return control
        if (
            url.startswith("https://")
            and parts.hostname
            and parts.port
            and parts.username is None
            and not parts.path
            and Path(control["cert_dir"]).is_absolute()
        ):
            return control
    except ValueError:
        pass
    raise ConfigError("Docker 需要 Unix socket 或 HTTPS 主机、端口及证书目录")


def load_config() -> dict:
    """安全读取 YAML，再用已设置的模块环境变量覆盖对应字段。

    环境变量未设置才回退到文件；端口和 RCON 超时先按十进制转换为整数。
    合并后统一校验，因此环境变量可补齐缺失字段或替换文件中的无效值。
    文档和顶层模块默认启用，开关环境变量仅接受 true/false（忽略大小写）。
    关闭的模块仅返回 enabled=False，跳过其余字段和业务环境变量的校验。

    文件必须存在且包含有效 YAML 映射，顶层和启用模块的未知字段视为错误。
    每次调用重新读取文件与环境变量；应用运行期间不自动热更新。
    """
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"无法读取或解析配置文件：{CONFIG_PATH}") from exc
    if not isinstance(data, dict):
        raise ConfigError("config.yaml 顶层必须为映射")
    disabled_modules = {}
    for section, field_names in (
        ("app", ("name", "host", "port")),
        (
            "rcon",
            ("host", "port", "password", "timeout"),
        ),
        ("gtnh", ()),
        ("health_check", ()),
    ):
        settings = data.setdefault(section, {})
        if not isinstance(settings, dict):
            raise ConfigError(f"config.yaml 的 {section} 必须为映射")
        if section != "app":
            settings["enabled"] = _load_enabled(
                settings, section, f"{section.upper()}_ENABLED"
            )
            if not settings["enabled"]:
                disabled_modules[section] = {"enabled": False}
                del data[section]
                continue
        for field in field_names:
            env_name = f"{section}_{field}".upper()
            if env_name in os.environ:
                value = os.environ[env_name]
                if field in ("port", "timeout"):
                    try:
                        value = int(value, 10)
                    except ValueError as exc:
                        raise ConfigError(f"{env_name} 必须是十进制整数") from exc
                settings[field] = value
    docs = data["app"].setdefault("docs", {})
    if not isinstance(docs, dict):
        raise ConfigError("config.yaml 的 app.docs 必须为映射")
    docs["enabled"] = _load_enabled(docs, "app.docs", "APP_DOCS_ENABLED")
    try:
        if "gtnh" in data:
            data["gtnh"]["control"] = _load_control(data["gtnh"].get("control", {}))
        loaded = _ConfigSchema(exclude=tuple(disabled_modules)).load(data)
        return loaded | disabled_modules
    except ValidationError as exc:
        raise ConfigError(f"合并后的应用配置无效：{exc.messages}") from exc
