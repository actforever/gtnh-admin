"""GTNH 接口的查询参数和 OpenAPI 响应模型。"""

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


class RconStatusSchema(Schema):
    connected = fields.Boolean(required=True)
    authenticated = fields.Boolean(required=True)
    elapsed_ms = fields.Float(
        required=True,
        validate=validate.Range(min=0),
        metadata={"description": "本次连接、认证及关闭的总耗时（毫秒）"},
    )


class RconStatusResponseSchema(ApiResponseSchema):
    data = fields.Nested(RconStatusSchema, required=True)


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
        required=True, metadata={"description": "服务端返回的原始成功回复"}
    )


class WhitelistChangeResponseSchema(ApiResponseSchema):
    data = fields.Nested(WhitelistChangeSchema, required=True)


class ControlStatusSchema(Schema):
    driver = fields.String(required=True)
    state = fields.String(required=True, metadata={"description": "驱动报告的原始状态"})
    running = fields.Boolean(
        required=True,
        metadata={"description": "容器处于 running 状态，游戏可能仍在加载"},
    )


class ControlResponseSchema(ApiResponseSchema):
    data = fields.Nested(ControlStatusSchema, required=True)
