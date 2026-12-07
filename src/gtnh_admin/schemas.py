"""GTNH 控制接口的 OpenAPI 响应结构。"""

from marshmallow import Schema, fields

from common.http.schemas import ApiResponseSchema


class ServerStateSchema(Schema):
    state = fields.String(
        required=True,
        metadata={"description": "服务当前状态（含 removing），不存在为 absent"},
    )
    running = fields.Boolean(
        required=True, metadata={"description": "运行不代表游戏已就绪"}
    )
    checked_at = fields.DateTime(required=True)


class ControlResponseSchema(ApiResponseSchema):
    data = fields.Nested(ServerStateSchema, required=True)


class SubmissionSchema(Schema):
    accepted = fields.Boolean(
        required=True, metadata={"description": "是否创建了新任务"}
    )
    in_progress = fields.Boolean(
        required=True,
        metadata={"description": "本次已提交后台任务，或服务当前正在移除"},
    )
    state = fields.String(
        required=True,
        metadata={"description": "提交前检查到的服务状态，不是任务结果"},
    )


class ControlOperationResponseSchema(ApiResponseSchema):
    data = fields.Nested(SubmissionSchema, required=True)


class ControlInfoSchema(Schema):
    healthy = fields.Boolean(required=True)
    elapsed_ms = fields.Float(required=True)


class ControlInfoResponseSchema(ApiResponseSchema):
    data = fields.Nested(ControlInfoSchema, required=True)
