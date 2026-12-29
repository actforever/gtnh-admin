"""GTNH 控制与快照接口的请求和响应结构。"""

from marshmallow import (
    Schema,
    ValidationError,
    fields,
    pre_load,
    validate,
    validates_schema,
)

from common.http.schemas import ApiResponseSchema

# 兼容 Python 与 OpenAPI 的 JavaScript 正则，并严格拒绝末尾换行。
_PLAYER_NAME_PATTERN = r"^[A-Za-z0-9_]{1,16}(?![\s\S])"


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
        fields.String(validate=validate.Regexp(_PLAYER_NAME_PATTERN)),
        required=True,
        metadata={"description": "在线玩家名列表"},
    )


class OnlinePlayersResponseSchema(ApiResponseSchema):
    data = fields.Nested(OnlinePlayersSchema, required=True, allow_none=True)


class PlayerNameQuerySchema(Schema):
    player_name = fields.String(
        required=True,
        validate=validate.Regexp(_PLAYER_NAME_PATTERN),
        metadata={"description": "1 至 16 位英文字母、数字或下划线，兼容早期短名称"},
    )


class RconInfoSchema(Schema):
    healthy = fields.Boolean(required=True)
    elapsed_ms = fields.Float(
        required=True,
        validate=validate.Range(min=0),
        metadata={"description": "本次连接、认证及关闭的总耗时（毫秒）"},
    )


class RconInfoResponseSchema(ApiResponseSchema):
    data = fields.Nested(RconInfoSchema, required=True, allow_none=True)


class SnapshotStartSchema(Schema):
    id = fields.UUID()
    accepted = fields.Boolean(required=True, metadata={"description": "是否新提交快照"})


class SnapshotStartResponseSchema(ApiResponseSchema):
    data = fields.Nested(SnapshotStartSchema, required=True, allow_none=True)


class WhitelistSchema(Schema):
    count = fields.Integer(required=True, validate=validate.Range(min=0))
    players = fields.List(
        fields.String(validate=validate.Regexp(_PLAYER_NAME_PATTERN)),
        required=True,
    )


class WhitelistResponseSchema(ApiResponseSchema):
    data = fields.Nested(WhitelistSchema, required=True, allow_none=True)


class WhitelistChangeSchema(Schema):
    player_name = fields.String(required=True)
    whitelisted = fields.Boolean(
        required=True, metadata={"description": "服务端回复所确认的白名单成员状态"}
    )
    changed = fields.Boolean(
        required=True, metadata={"description": "本次写命令是否确认修改了名单"}
    )
    response = fields.String(
        required=True,
        metadata={"description": "写命令原始回复，预查后跳过写入时为空字符串"},
    )


class WhitelistChangeResponseSchema(ApiResponseSchema):
    data = fields.Nested(WhitelistChangeSchema, required=True, allow_none=True)


class ServerStateSchema(Schema):
    state = fields.String(
        required=True,
        metadata={
            "description": "服务阶段",
            "enum": [
                "starting",
                "started",
                "stopping",
                "stopped",
                "restarting",
                "restoring",
                "unavailable",
            ],
        },
    )
    running = fields.Boolean(
        required=True, metadata={"description": "服务进程是否正在运行"}
    )
    ready = fields.Boolean(
        required=True,
        metadata={"description": "当前进程是否已输出启动完成标志且尚未开始停服"},
    )
    checked_at = fields.DateTime(required=True)


class ControlResponseSchema(ApiResponseSchema):
    data = fields.Nested(ServerStateSchema, required=True, allow_none=True)


class SubmissionSchema(Schema):
    operation_id = fields.UUID()
    accepted = fields.Boolean(
        required=True, metadata={"description": "是否创建了新任务"}
    )
    in_progress = fields.Boolean(
        required=True,
        metadata={"description": "本次已提交后台任务，或服务当前正在移除"},
    )
    state = fields.String(
        required=True,
        metadata={
            "description": "提交前检查到的服务阶段，不是任务结果",
            "enum": [
                "starting",
                "started",
                "stopping",
                "stopped",
                "restarting",
                "restoring",
                "unavailable",
            ],
        },
    )


class ControlOperationResponseSchema(ApiResponseSchema):
    data = fields.Nested(SubmissionSchema, required=True, allow_none=True)


class ControlCleanupSchema(Schema):
    removed = fields.Boolean(
        required=True, metadata={"description": "本次是否删除了服务资源"}
    )


class ControlCleanupResponseSchema(ApiResponseSchema):
    data = fields.Nested(ControlCleanupSchema, required=True, allow_none=True)


class ControlLogsQuerySchema(Schema):
    lines = fields.Integer(load_default=10, validate=validate.Range(min=1, max=100))
    skip = fields.Integer(load_default=0, validate=validate.Range(min=0, max=9999))

    @validates_schema
    def check_window(self, data, **kwargs):
        if data["lines"] + data["skip"] > 10000:
            raise ValidationError("最多查询最近 10000 行日志")


class ControlLogsSchema(Schema):
    lines = fields.List(fields.String(), required=True)


class ControlLogsResponseSchema(ApiResponseSchema):
    data = fields.Nested(ControlLogsSchema, required=True, allow_none=True)


class ControlInfoSchema(Schema):
    healthy = fields.Boolean(required=True)
    elapsed_ms = fields.Float(required=True)


class ControlInfoResponseSchema(ApiResponseSchema):
    data = fields.Nested(ControlInfoSchema, required=True, allow_none=True)


class SnapshotQuerySchema(Schema):
    snapshot_id = fields.UUID()
    target = fields.String(
        validate=validate.Length(min=1, max=255),
        metadata={"description": "显示名称、至少 4 位的唯一 ID 前缀或完整 UUID"},
    )

    @validates_schema
    def check_target(self, data, **kwargs):
        if len(data) != 1 or ("target" in data and not data["target"].strip()):
            raise ValidationError("请指定 snapshot_id 或 target，二者不能同时传入")


class SnapshotDeleteSchema(Schema):
    snapshot_id = fields.List(
        fields.UUID(),
        required=True,
        validate=validate.Length(min=1),
        metadata={"description": "每个快照传一个 snapshot_id，不能重复指定同一快照"},
    )


class OperationQuerySchema(Schema):
    operation_id = fields.UUID(metadata={"description": "省略时返回最近一次任务"})


class SnapshotCreateSchema(Schema):
    display_name = fields.String(validate=validate.Length(min=1, max=80))
    description = fields.String(allow_none=True, validate=validate.Length(max=500))
    tags = fields.List(fields.String(validate=validate.Length(min=1)))

    @pre_load
    def normalize_metadata(self, data, **kwargs):
        if not isinstance(data, dict):
            return data
        for key in ("display_name", "description"):
            if isinstance(data.get(key), str):
                data[key] = data[key].strip() or None
        tags = data.get("tags")
        if isinstance(tags, list) and all(isinstance(tag, str) for tag in tags):
            data["tags"] = list(dict.fromkeys(tag.strip() for tag in tags))
        return data


class SnapshotMetadataUpdateSchema(SnapshotCreateSchema):
    snapshot_id = fields.UUID(required=True)
    display_name = fields.String(
        allow_none=True,
        validate=validate.Length(max=80),
        metadata={"description": "展示名称；null 或空字符串恢复为默认名称"},
    )

    @validates_schema
    def require_change(self, data, **kwargs):
        if not data.keys() & {"display_name", "description", "tags"}:
            raise ValidationError("至少提供 display_name、description 或 tags")


class SnapshotSchema(Schema):
    id = fields.UUID(required=True)
    filename = fields.String(required=True, metadata={"description": "仅供展示"})
    display_name = fields.String(
        required=True, metadata={"description": "默认使用文件名，ZIP 去掉末尾 .zip"}
    )
    description = fields.String(required=True, allow_none=True)
    tags = fields.List(fields.String(), required=True)
    source = fields.String(
        required=True, validate=validate.OneOf(["auto", "manual", "checkpoint"])
    )
    size = fields.Integer(required=True, metadata={"description": "快照字节数"})
    created_at = fields.DateTime(
        required=True, metadata={"description": "任务提交时间或文件修改时间（UTC）"}
    )
    status = fields.String(
        required=True,
        metadata={"enum": ["creating", "pending", "ready", "invalid", "failed"]},
    )
    kind = fields.String(required=True, validate=validate.OneOf(["zip", "directory"]))


class SnapshotListSchema(Schema):
    count = fields.Integer(required=True)
    snapshots = fields.List(fields.Nested(SnapshotSchema), required=True)


class SnapshotListResponseSchema(ApiResponseSchema):
    data = fields.Nested(SnapshotListSchema, required=True, allow_none=True)


class SnapshotResponseSchema(ApiResponseSchema):
    data = fields.Nested(SnapshotSchema, required=True, allow_none=True)


class RestoreSubmissionSchema(Schema):
    operation_id = fields.UUID(required=True)
    accepted = fields.Boolean(required=True)
    in_progress = fields.Boolean(required=True)


class RestoreResponseSchema(ApiResponseSchema):
    data = fields.Nested(RestoreSubmissionSchema, required=True, allow_none=True)


class SnapshotStatusSchema(Schema):
    operation_id = fields.UUID(required=True, allow_none=True)
    snapshot_id = fields.UUID(required=True, allow_none=True)
    state = fields.String(
        required=True,
        metadata={
            "enum": [
                "idle",
                "preparing",
                "extracting",
                "switching",
                "compensating",
                "succeeded",
                "stopping_service",
                "starting_service",
                "succeeded_start_failed",
                "succeeded_start_timeout",
                "failed",
                "recovery_required",
            ]
        },
    )
    step = fields.Integer(
        required=True, metadata={"description": "已切换的目录步数，0 至 4"}
    )
    error = fields.String(required=True, allow_none=True)
    created_at = fields.DateTime(required=True, allow_none=True)
    restart_after = fields.Boolean(required=True)


class SnapshotStatusResponseSchema(ApiResponseSchema):
    data = fields.Nested(SnapshotStatusSchema, required=True, allow_none=True)
