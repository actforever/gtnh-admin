"""加载项目根目录配置，并按环境变量 > config.yaml 的优先级合并。"""

import os
from pathlib import Path

import yaml
from marshmallow import Schema, ValidationError, fields, validate

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config.yaml"


class ConfigError(ValueError):
    """配置文件无法加载，或合并环境变量后的配置校验失败。"""


def _not_blank(value: str) -> None:
    if not value.strip():
        raise ValidationError("不能为空或仅包含空白")


class _DocsSchema(Schema):
    enabled = fields.Boolean(load_default=True)


class _AppSchema(Schema):
    docs = fields.Nested(_DocsSchema, required=True)
    name = fields.String(required=True, validate=_not_blank)
    host = fields.String(required=True, validate=validate.Regexp(r"\A\S+\Z"))
    port = fields.Integer(
        required=True, strict=True, validate=validate.Range(min=1, max=65535)
    )


class _GtnhSchema(Schema):
    rcon_host = fields.String(
        load_default="127.0.0.1", validate=validate.Regexp(r"\A\S+\Z")
    )
    rcon_port = fields.Integer(
        load_default=25575, strict=True, validate=validate.Range(min=1, max=65535)
    )
    rcon_password = fields.String(load_default="")
    rcon_timeout = fields.Integer(
        load_default=5, strict=True, validate=validate.Range(min=1)
    )


class _ConfigSchema(Schema):
    app = fields.Nested(_AppSchema, required=True)
    gtnh = fields.Nested(_GtnhSchema, required=True)


def load_config() -> dict:
    """安全读取 YAML，再用已设置的 APP_*、GTNH_* 环境变量覆盖对应字段。

    环境变量未设置才回退到文件；端口和 RCON 超时先按十进制转换为整数。
    合并后统一校验，因此环境变量可补齐缺失字段或替换文件中的无效值。
    app.docs.enabled 默认开启，环境变量仅接受 true/false（忽略大小写）。
    gtnh 字段缺失时使用默认值；空密码保留为空字符串。

    文件必须存在且包含有效 YAML 映射，未知配置字段仍视为错误。
    每次调用重新读取文件与环境变量；应用运行期间不自动热更新。
    """
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"无法读取或解析配置文件：{CONFIG_PATH}") from exc
    if not isinstance(data, dict):
        raise ConfigError("config.yaml 顶层必须为映射")
    for section, field_names in (
        ("app", ("name", "host", "port")),
        (
            "gtnh",
            ("rcon_host", "rcon_port", "rcon_password", "rcon_timeout"),
        ),
    ):
        settings = data.setdefault(section, {})
        if not isinstance(settings, dict):
            raise ConfigError(f"config.yaml 的 {section} 必须为映射")
        for field in field_names:
            env_name = f"{section}_{field}".upper()
            if env_name in os.environ:
                value = os.environ[env_name]
                if field in ("port", "rcon_port", "rcon_timeout"):
                    try:
                        value = int(value, 10)
                    except ValueError as exc:
                        raise ConfigError(f"{env_name} 必须是十进制整数") from exc
                settings[field] = value
    docs = data["app"].setdefault("docs", {})
    if not isinstance(docs, dict):
        raise ConfigError("config.yaml 的 app.docs 必须为映射")
    if "APP_DOCS_ENABLED" in os.environ:
        value = os.environ["APP_DOCS_ENABLED"].lower()
        if value not in ("true", "false"):
            raise ConfigError("APP_DOCS_ENABLED 必须是 true 或 false")
        docs["enabled"] = value == "true"
    if "enabled" in docs and not isinstance(docs["enabled"], bool):
        raise ConfigError("app.docs.enabled 必须为布尔值")
    try:
        return _ConfigSchema().load(data)
    except ValidationError as exc:
        raise ConfigError(f"合并后的应用配置无效：{exc.messages}") from exc
