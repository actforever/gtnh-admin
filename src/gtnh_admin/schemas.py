"""在线玩家查询的 OpenAPI 响应模型。"""

from marshmallow import Schema, fields, validate

from common.http.schemas import ApiResponseSchema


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
        fields.String(validate=validate.Regexp(r"\A[A-Za-z0-9_]{1,16}\Z")),
        required=True,
        metadata={"description": "在线玩家名列表"},
    )


class OnlinePlayersResponseSchema(ApiResponseSchema):
    data = fields.Nested(OnlinePlayersSchema, required=True)
