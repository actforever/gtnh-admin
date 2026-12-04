"""GTNH 生命周期响应模型。"""

from marshmallow import Schema, fields

from common.http.schemas import ApiResponseSchema


class ControlStatusSchema(Schema):
    driver = fields.String(required=True)
    state = fields.String(required=True, metadata={"description": "驱动报告的原始状态"})
    running = fields.Boolean(
        required=True,
        metadata={"description": "容器处于 running 状态，游戏可能仍在加载"},
    )


class ControlResponseSchema(ApiResponseSchema):
    data = fields.Nested(ControlStatusSchema, required=True)
