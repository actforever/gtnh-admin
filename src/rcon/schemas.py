"""RCON 接口的查询参数和 OpenAPI 响应模型。"""

from marshmallow import Schema, fields, validate

from common.http.schemas import ApiResponseSchema

# 兼容 Python 与 OpenAPI 的 JavaScript 正则，并严格拒绝末尾换行。
_PLAYER_NAME_PATTERN = r"^[A-Za-z0-9_]{1,16}(?![\s\S])"


class OnlinePlayersSchema(Schema):
    online_count = fields.Integer(
        required=True,
        validate=validate.Range(min=0),
        metadata={"description": "当前在线人数"},
    )
    max_players = fields.Integer(
        required=True,
        validate=validate.Range(min=0),
        metadata={"description": "服务端配置的人数上限"},
    )
    players = fields.List(
        fields.String(validate=validate.Regexp(_PLAYER_NAME_PATTERN)),
        required=True,
        metadata={"description": "在线玩家名列表"},
    )


class OnlinePlayersResponseSchema(ApiResponseSchema):
    data = fields.Nested(OnlinePlayersSchema, required=True)


class PlayerNameQuerySchema(Schema):
    player_name = fields.String(
        required=True,
        validate=validate.Regexp(_PLAYER_NAME_PATTERN),
        metadata={"description": "1 至 16 位英文字母、数字或下划线，兼容早期短名称"},
    )


class RconInfoSchema(Schema):
    healthy = fields.Boolean(required=True)
    elapsed_ms = fields.Float(
        required=True,
        validate=validate.Range(min=0),
        metadata={"description": "本次连接、认证及关闭的总耗时（毫秒）"},
    )


class RconInfoResponseSchema(ApiResponseSchema):
    data = fields.Nested(RconInfoSchema, required=True)


class BackupStartSchema(Schema):
    accepted = fields.Boolean(required=True, metadata={"description": "是否新提交备份"})


class BackupStartResponseSchema(ApiResponseSchema):
    data = fields.Nested(BackupStartSchema, required=True)


class WhitelistSchema(Schema):
    count = fields.Integer(required=True, validate=validate.Range(min=0))
    players = fields.List(
        fields.String(validate=validate.Regexp(_PLAYER_NAME_PATTERN)),
        required=True,
    )


class WhitelistResponseSchema(ApiResponseSchema):
    data = fields.Nested(WhitelistSchema, required=True)


class WhitelistChangeSchema(Schema):
    player_name = fields.String(required=True)
    whitelisted = fields.Boolean(
        required=True, metadata={"description": "服务端回复所确认的白名单成员状态"}
    )
    response = fields.String(
        required=True,
        metadata={"description": "服务端原始回复，移除时也可能表示玩家已不在白名单"},
    )


class WhitelistChangeResponseSchema(ApiResponseSchema):
    data = fields.Nested(WhitelistChangeSchema, required=True)
