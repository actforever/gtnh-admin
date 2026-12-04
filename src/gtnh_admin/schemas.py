"""GTNH 控制接口的 OpenAPI 响应结构。"""

from marshmallow import Schema, fields, validate

from common.http.schemas import ApiResponseSchema


class ServerStateSchema(Schema):
    state = fields.String(required=True, metadata={"description": "容器状态或 absent"})
    running = fields.Boolean(
        required=True, metadata={"description": "运行不代表游戏已就绪"}
    )
    container_id = fields.String(required=True, allow_none=True)
    checked_at = fields.DateTime(required=True)


class OperationSchema(Schema):
    id = fields.String(required=True)
    action = fields.String(required=True)
    status = fields.String(
        required=True,
        validate=validate.OneOf(
            [
                "running",
                "succeeded",
                "failed",
                "uncertain",
                "interrupted",
            ]
        ),
    )
    started_at = fields.DateTime(required=True)
    finished_at = fields.DateTime(required=True, allow_none=True)
    error = fields.String(allow_none=True)
    unconfirmed_stop = fields.Boolean(required=True)
    message = fields.String(required=True)
    result = fields.Nested(ServerStateSchema)


class ControlStatusSchema(ServerStateSchema):
    operation = fields.Nested(OperationSchema, required=True, allow_none=True)


class ControlResponseSchema(ApiResponseSchema):
    data = fields.Nested(ControlStatusSchema, required=True)


class SubmissionSchema(Schema):
    accepted = fields.Boolean(
        required=True, metadata={"description": "是否创建了新任务"}
    )
    operation = fields.Nested(OperationSchema, required=True, allow_none=True)
    message = fields.String(required=True)


class ControlOperationResponseSchema(ApiResponseSchema):
    data = fields.Nested(SubmissionSchema, required=True)


class EngineSchema(Schema):
    version = fields.String(allow_none=True)
    os = fields.String(allow_none=True)
    architecture = fields.String(allow_none=True)
    cpus = fields.Integer(allow_none=True)
    memory_bytes = fields.Integer(allow_none=True)


class ControlInfoSchema(Schema):
    type = fields.String(required=True)
    healthy = fields.Boolean(required=True)
    url = fields.String(required=True)
    elapsed_ms = fields.Float(required=True)
    engine = fields.Nested(EngineSchema)
    error = fields.String()
    message = fields.String()


class ControlInfoResponseSchema(ApiResponseSchema):
    data = fields.Nested(ControlInfoSchema, required=True)
