"""GTNH 控制接口的 OpenAPI 响应结构。"""

from marshmallow import Schema, fields

from common.http.schemas import ApiResponseSchema


class ServerStateSchema(Schema):
    state = fields.String(
        required=True,
        metadata={"description": "Docker 当前状态（含 removing），不存在为 absent"},
    )
    message = fields.String(required=True, metadata={"description": "当前状态说明"})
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
        metadata={"description": "本次已提交后台任务，或 Docker 当前正在移除容器"},
    )
    state = fields.String(
        required=True,
        metadata={"description": "提交前检查到的 Docker 状态，不是任务结果"},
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
