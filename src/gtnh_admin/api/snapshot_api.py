"""GTNH 快照管理与存档恢复。"""

from http import HTTPStatus

from flask import current_app, request
from flask_smorest import Blueprint
from marshmallow import RAISE

from common.http import api_response as response
from common.http.schemas import TRACE_ID_HEADERS, TRACE_PARAMETERS, ApiResponseSchema
from gtnh_admin.api.control_api import handle_control_error
from gtnh_admin.api.rcon_api import handle_rcon_error
from gtnh_admin.schemas import (
    OperationQuerySchema,
    RestoreResponseSchema,
    SnapshotCreateSchema,
    SnapshotDeleteSchema,
    SnapshotListResponseSchema,
    SnapshotMetadataUpdateSchema,
    SnapshotQuerySchema,
    SnapshotResponseSchema,
    SnapshotStartResponseSchema,
    SnapshotStatusResponseSchema,
)
from gtnh_admin.service import rcon_service
from gtnh_admin.service import snapshot_service as service
from gtnh_admin.service.control_service import ControlConflict, ControlError
from gtnh_admin.service.snapshot_events import SNAPSHOT_BUSY, submission_lock

bp = Blueprint("gtnh_snapshot", __name__, description="GTNH 快照与恢复")
bp.register_error_handler(ControlError, handle_control_error)
bp.register_error_handler(rcon_service.RconServiceError, handle_rcon_error)
_ERRORS = {
    service.SnapshotNotConfigured: (
        response.CODE_SNAPSHOT_NOT_CONFIGURED,
        HTTPStatus.SERVICE_UNAVAILABLE,
    ),
    service.SnapshotNotFound: (response.CODE_SNAPSHOT_NOT_FOUND, HTTPStatus.NOT_FOUND),
    service.SnapshotConflict: (response.CODE_SNAPSHOT_CONFLICT, HTTPStatus.CONFLICT),
    service.SnapshotStorageError: (
        response.CODE_SNAPSHOT_STORAGE,
        HTTPStatus.SERVICE_UNAVAILABLE,
    ),
}


@bp.errorhandler(service.SnapshotError)
def handle_snapshot_error(ex):
    code, status = _ERRORS[type(ex)]
    return response.fail(str(ex), code=code, http=status)


@bp.before_request
def reject_extra_input():
    accepts_json = request.endpoint == "gtnh_snapshot.update_metadata" or (
        request.endpoint == "gtnh_snapshot.create" and request.is_json
    )
    if not accepts_json and request.stream.read(1):
        return response.fail("不接受请求体或重复参数")
    if any(
        len(v) != 1
        and not (request.endpoint == "gtnh_snapshot.delete" and k == "snapshot_id")
        for k, v in request.args.lists()
    ):
        return response.fail("不接受请求体或重复参数")
    if request.args and request.endpoint in (
        "gtnh_snapshot.create",
        "gtnh_snapshot.list_snapshots",
        "gtnh_snapshot.update_metadata",
    ):
        return response.fail("接口不接受参数")


@bp.after_app_request
def disable_cache(result):
    if request.blueprint == bp.name:
        result.cache_control.no_store = True
    return result


def _response(schema, http=HTTPStatus.OK):
    def decorate(view):
        view = bp.response(http, schema, headers=TRACE_ID_HEADERS)(view)
        for status in (400, 404, 409, 422, 502, 503, 504):
            view = bp.alt_response(
                status, schema=ApiResponseSchema, headers=TRACE_ID_HEADERS
            )(view)
        return view

    return decorate


def _snapshot():
    return current_app.extensions["gtnh_snapshot"]


@bp.route("/gtnh/snapshot/create", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(SnapshotCreateSchema, location="json", unknown=RAISE, required=False)
@_response(SnapshotStartResponseSchema, HTTPStatus.ACCEPTED)
def create(arguments):
    """申请创建快照，完成后自动入库。"""
    control = current_app.extensions["gtnh_control"]
    snapshot = _snapshot()
    with submission_lock(snapshot.workspace), control.maintenance_window():
        status = control.status()
        if not status["ready"]:
            raise ControlConflict(status["message"])
        monitor = snapshot.monitor
        if monitor is None:
            raise service.SnapshotNotConfigured("尚未配置 GTNH 快照目录")
        data = monitor.submit(
            lambda name: rcon_service.create_snapshot(
                current_app.config["GTNH"]["rcon"], name
            ),
            arguments.get("display_name"),
        )
    message = "开始创建快照" if data["accepted"] else SNAPSHOT_BUSY
    return response.ok(data, message=message), HTTPStatus.ACCEPTED


@bp.route("/gtnh/snapshot/delete", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(SnapshotDeleteSchema, location="query", unknown=RAISE)
@_response(ApiResponseSchema)
def delete(arguments):
    """永久删除一个或多个已就绪快照。"""
    ids = [str(uid) for uid in arguments["snapshot_id"]]
    if len(set(ids)) != len(ids):
        return response.fail("快照 ID 重复")
    _snapshot().delete(ids)
    return response.ok(
        message="已删除快照" if len(ids) == 1 else f"已删除 {len(ids)} 个快照"
    )


@bp.route("/gtnh/snapshot/metadata", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(SnapshotMetadataUpdateSchema, location="json", unknown=RAISE)
@_response(SnapshotResponseSchema)
def update_metadata(arguments):
    """更新快照展示名称和描述，不修改原始 ZIP 文件名。"""
    snapshot_id = str(arguments.pop("snapshot_id"))
    return response.ok(_snapshot().update_metadata(snapshot_id, arguments))


@bp.route("/gtnh/snapshot/list", methods=["GET"], parameters=TRACE_PARAMETERS)
@_response(SnapshotListResponseSchema)
def list_snapshots():
    """按创建时间倒序查询所有快照，包括恢复前自动保留的存档。"""
    return response.ok(_snapshot().list_snapshots())


@bp.route("/gtnh/snapshot/restore", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(SnapshotQuerySchema, location="query", unknown=RAISE)
@_response(RestoreResponseSchema, HTTPStatus.ACCEPTED)
def restore(arguments):
    """恢复指定快照，保留当前存档为新快照。"""
    result = _snapshot().restore(str(arguments["snapshot_id"]))
    return response.ok(result, message="已提交恢复操作"), HTTPStatus.ACCEPTED


@bp.route("/gtnh/snapshot/status", methods=["GET"], parameters=TRACE_PARAMETERS)
@bp.arguments(OperationQuerySchema, location="query", unknown=RAISE)
@_response(SnapshotStatusResponseSchema)
def status(arguments):
    """查询指定或最近一次任务的恢复状态。"""
    return response.ok(_snapshot().status(**{k: str(v) for k, v in arguments.items()}))
