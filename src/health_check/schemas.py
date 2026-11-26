"""健康检查接口的 OpenAPI 响应模型。"""

from marshmallow import Schema, fields, validate

from common.http.schemas import ApiResponseSchema


class HealthStatusSchema(Schema):
    status = fields.String(required=True, validate=validate.OneOf(["ok"]))


class HealthCheckResponseSchema(ApiResponseSchema):
    data = fields.Nested(HealthStatusSchema, required=True)
