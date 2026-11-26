"""加载项目根目录的 config.yaml，不依赖进程当前工作目录。"""

from pathlib import Path

import yaml
from marshmallow import Schema, ValidationError, fields, validate

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config.yaml"


class ConfigError(ValueError):
    """配置文件缺失、无法解析或字段校验失败。"""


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
    """读取并校验配置，返回形如 {"app": {"name": ..., "host": ..., "port": ...}}。

    使用 safe_load，只接受普通 YAML 数据，不构造 Python 对象。
    三个字段均必填，port 必须是 1 至 65535 的整数；未知字段视为错误。
    每次调用重新读取文件，不缓存，也不在导入模块时加载。
    应用工厂在启动时调用本函数；修改配置后需重启已启动的应用。
    """
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"无法读取或解析配置文件：{CONFIG_PATH}") from exc
    try:
        return _ConfigSchema().load(data)
    except ValidationError as exc:
        raise ConfigError(f"config.yaml 配置无效：{exc.messages}") from exc
