"""Shared OpenAPI response schema."""

from marshmallow import Schema, fields


class ApiResponseSchema(Schema):
    code = fields.Integer(required=True)
    message = fields.String(required=True)
    data = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        allow_none=True,
        metadata={"description": "接口业务数据对象"},
    )
    trace_id = fields.String(required=True)
