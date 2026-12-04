"""GTNH 控制接口的 OpenAPI 响应结构。"""

from marshmallow import Schema, fields

from common.http.schemas import ApiResponseSchema


class ServerStateSchema(Schema):
    state = fields.String(required=True, metadata={"description": "容器状态或 absent"})
    running = fields.Boolean(
        required=True, metadata={"description": "运行不代表游戏已就绪"}
    )
    container_id = fields.String(required=True, allow_none=True)
    checked_at = fields.DateTime(required=True)


class ControlResponseSchema(ApiResponseSchema):
    data = fields.Nested(ServerStateSchema, required=True)


class SubmissionSchema(Schema):
    accepted = fields.Boolean(
        required=True, metadata={"description": "是否创建了新任务"}
    )
    in_progress = fields.Boolean(
        required=True,
        metadata={"description": "本次请求是否已提交后台执行，不表示全局忙碌状态"},
    )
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
