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


class _AppSchema(Schema):
    name = fields.String(required=True, validate=_not_blank)
    host = fields.String(required=True, validate=validate.Regexp(r"\A\S+\Z"))
    port = fields.Integer(
        required=True, strict=True, validate=validate.Range(min=1, max=65535)
    )


class _ConfigSchema(Schema):
    app = fields.Nested(_AppSchema, required=True)


def load_config() -> dict:
    """安全读取 YAML，再用 APP_NAME、APP_HOST、APP_PORT 覆盖对应字段。

    环境变量未设置才回退到文件；设置为空或无效值时直接报错。
    APP_PORT 先按十进制转换为整数，其他环境变量保留为字符串。
    合并后统一校验，因此环境变量可补齐缺失字段或替换文件中的无效值。

    文件必须存在且包含有效 YAML 映射，未知配置字段仍视为错误。
    每次调用重新读取文件与环境变量；应用运行期间不自动热更新。
    """
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"无法读取或解析配置文件：{CONFIG_PATH}") from exc
    if not isinstance(data, dict):
        raise ConfigError("config.yaml 顶层必须为映射")
    app_settings = data.setdefault("app", {})
    if not isinstance(app_settings, dict):
        raise ConfigError("config.yaml 的 app 必须为映射")
    for field in ("name", "host", "port"):
        env_name = f"APP_{field.upper()}"
        if env_name in os.environ:
            value = os.environ[env_name]
            if field == "port":
                try:
                    value = int(value, 10)
                except ValueError as exc:
                    raise ConfigError("APP_PORT 必须是十进制整数") from exc
            app_settings[field] = value
    try:
        return _ConfigSchema().load(data)
    except ValidationError as exc:
        raise ConfigError(f"合并后的应用配置无效：{exc.messages}") from exc
