"""GTNH 快照管理与存档恢复。"""

from http import HTTPStatus

from flask import request
from flask_smorest import Blueprint
from marshmallow import RAISE

from api import dispatch
from api.control_api import handle_control_error
from api.rcon_api import handle_rcon_error
from common.http import api_response as response
from common.http.schemas import TRACE_ID_HEADERS, TRACE_PARAMETERS, ApiResponseSchema
from core.snapshot_events import SNAPSHOT_BUSY
from schemas import (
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
from service import rcon_service
from service import snapshot_service as service
from service.control_service import ControlError

bp = Blueprint("gtnh_snapshot", __name__, description="GTNH 快照与恢复")
bp.register_error_handler(ControlError, handle_control_error)
bp.register_error_handler(rcon_service.RconServiceError, handle_rcon_error)
_ERRORS = {
    service.SnapshotNotConfigured: response.CODE_SNAPSHOT_NOT_CONFIGURED,
    service.SnapshotNotFound: response.CODE_SNAPSHOT_NOT_FOUND,
    service.SnapshotConflict: response.CODE_SNAPSHOT_CONFLICT,
    service.SnapshotStorageError: response.CODE_SNAPSHOT_STORAGE,
}


@bp.errorhandler(service.SnapshotError)
def handle_snapshot_error(ex):
    code = _ERRORS[type(ex)]
    return response.ok(message=str(ex), code=code)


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
        if http == HTTPStatus.ACCEPTED:
            view = bp.alt_response(
                HTTPStatus.OK,
                schema=schema,
                description="未提交新任务，请检查业务码",
                headers=TRACE_ID_HEADERS,
            )(view)
        for status in (400, 422):
            view = bp.alt_response(
                status, schema=ApiResponseSchema, headers=TRACE_ID_HEADERS
            )(view)
        return view

    return decorate


@bp.route("/snapshot/create", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(SnapshotCreateSchema, location="json", unknown=RAISE, required=False)
@_response(SnapshotStartResponseSchema, HTTPStatus.ACCEPTED)
def create(arguments):
    """申请创建快照，完成后自动入库。"""
    data = dispatch("snapshot.create", arguments)
    if not data["accepted"]:
        return response.ok(
            data, code=response.CODE_CONTROL_CONFLICT, message=SNAPSHOT_BUSY
        )
    return response.ok(data, message="开始创建快照"), HTTPStatus.ACCEPTED


@bp.route("/snapshot/delete", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(SnapshotDeleteSchema, location="query", unknown=RAISE)
@_response(ApiResponseSchema)
def delete(arguments):
    """永久删除一个或多个已就绪快照。"""
    ids = [str(uid) for uid in arguments["snapshot_id"]]
    if len(set(ids)) != len(ids):
        return response.fail("快照 ID 重复")
    dispatch("snapshot.delete", ids)
    return response.ok(
        message="已删除快照" if len(ids) == 1 else f"已删除 {len(ids)} 个快照"
    )


@bp.route("/snapshot/metadata", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(SnapshotMetadataUpdateSchema, location="json", unknown=RAISE)
@_response(SnapshotResponseSchema)
def update_metadata(arguments):
    """更新快照展示名称、标签和描述，不修改原始 ZIP 文件名。"""
    snapshot_id = str(arguments.pop("snapshot_id"))
    return response.ok(dispatch("snapshot.metadata", snapshot_id, arguments))


@bp.route("/snapshot/list", methods=["GET"], parameters=TRACE_PARAMETERS)
@_response(SnapshotListResponseSchema)
def list_snapshots():
    """按创建时间倒序查询所有快照，包括恢复前自动保留的存档。"""
    return response.ok(dispatch("snapshot.list"))


@bp.route("/snapshot/restore", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(SnapshotQuerySchema, location="query", unknown=RAISE)
@_response(RestoreResponseSchema, HTTPStatus.ACCEPTED)
def restore(arguments):
    """恢复指定快照，保留当前存档为新快照。"""
    if "target" in arguments:
        result = dispatch("snapshot.restore", None, arguments["target"].strip())
    else:
        result = dispatch("snapshot.restore", str(arguments["snapshot_id"]))
    return response.ok(result, message="已提交恢复操作"), HTTPStatus.ACCEPTED


@bp.route("/snapshot/status", methods=["GET"], parameters=TRACE_PARAMETERS)
@bp.arguments(OperationQuerySchema, location="query", unknown=RAISE)
@_response(SnapshotStatusResponseSchema)
def status(arguments):
    """查询指定或最近一次任务的恢复状态。"""
    return response.ok(
        dispatch("snapshot.status", {k: str(v) for k, v in arguments.items()})
    )
