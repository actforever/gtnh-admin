"""Shared OpenAPI response schema and trace header documentation."""

from marshmallow import Schema, fields

TRACE_ID_HEADERS = {
    "X-Trace-ID": {
        "description": (
            "请求追踪标识；复用有效的入站值，缺失或无效时生成新 UUID。"
            "仅用于日志关联，不用于身份或权限判断。"
        ),
        "schema": {
            "type": "string",
            "minLength": 1,
            "maxLength": 128,
            "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$",
        },
    }
}


TRACE_PARAMETERS = [
    {
        "in": "header",
        "name": "X-Trace-ID",
        "required": False,
        **TRACE_ID_HEADERS["X-Trace-ID"],
    }
]


class ApiResponseSchema(Schema):
    code = fields.Integer(
        required=True,
        metadata={"description": "HTTP 2xx 时，0 表示成功，非零表示业务错误。"},
    )
    message = fields.String(required=True)
    data = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        allow_none=True,
        metadata={"description": "接口业务数据对象"},
    )
