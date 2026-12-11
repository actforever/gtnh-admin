"""GTNH 控制与备份接口的请求和响应结构。"""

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


class BackupQuerySchema(Schema):
    backup_id = fields.UUID(required=True)


class RollbackQuerySchema(Schema):
    operation_id = fields.UUID(
        required=True, metadata={"description": "回到该操作之前的存档"}
    )


class OperationQuerySchema(Schema):
    operation_id = fields.UUID(metadata={"description": "省略时返回最近一次任务"})


class BackupSchema(Schema):
    id = fields.UUID(required=True)
    filename = fields.String(required=True, metadata={"description": "仅供展示"})
    size = fields.Integer(required=True, metadata={"description": "压缩包字节数"})
    created_at = fields.DateTime(
        required=True, metadata={"description": "文件修改时间（UTC）"}
    )
    status = fields.String(
        required=True, metadata={"enum": ["pending", "ready", "invalid"]}
    )


class BackupListSchema(Schema):
    count = fields.Integer(required=True)
    backups = fields.List(fields.Nested(BackupSchema), required=True)


class BackupListResponseSchema(ApiResponseSchema):
    data = fields.Nested(BackupListSchema, required=True)


class RestoreSubmissionSchema(Schema):
    operation_id = fields.UUID(required=True)
    accepted = fields.Boolean(required=True)
    in_progress = fields.Boolean(required=True)


class RestoreResponseSchema(ApiResponseSchema):
    data = fields.Nested(RestoreSubmissionSchema, required=True)


class BackupStatusSchema(Schema):
    operation_id = fields.UUID(required=True, allow_none=True)
    backup_id = fields.UUID(required=True, allow_none=True)
    state = fields.String(
        required=True,
        metadata={
            "enum": [
                "idle",
                "preparing",
                "extracting",
                "switching",
                "succeeded",
                "rolling_back",
                "rolled_back",
                "failed",
                "recovery_required",
            ]
        },
    )
    action = fields.String(required=True, allow_none=True)
    step = fields.Integer(
        required=True, metadata={"description": "已切换的目录步数，0 至 4"}
    )
    error = fields.String(required=True, allow_none=True)
    source_operation_id = fields.UUID(required=True, allow_none=True)
    created_at = fields.DateTime(required=True, allow_none=True)
    can_rollback = fields.Boolean(required=True)


class BackupStatusResponseSchema(ApiResponseSchema):
    data = fields.Nested(BackupStatusSchema, required=True)


class BackupHistorySchema(Schema):
    operations = fields.List(fields.Nested(BackupStatusSchema), required=True)


class BackupHistoryResponseSchema(ApiResponseSchema):
    data = fields.Nested(BackupHistorySchema, required=True)
