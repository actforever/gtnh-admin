"""GTNH 备份目录、删除和可撤销的停服恢复。"""

from http import HTTPStatus

from flask import current_app, request
from flask_smorest import Blueprint
from marshmallow import RAISE

from common.http import api_response as response
from common.http.schemas import TRACE_ID_HEADERS, TRACE_PARAMETERS, ApiResponseSchema
from gtnh_admin.api.control_api import handle_control_error
from gtnh_admin.schemas import (
    BackupHistoryResponseSchema,
    BackupListResponseSchema,
    BackupMetadataUpdateSchema,
    BackupQuerySchema,
    BackupResponseSchema,
    BackupStatusResponseSchema,
    OperationQuerySchema,
    RestoreResponseSchema,
    RollbackQuerySchema,
)
from gtnh_admin.service import backup_service as service
from gtnh_admin.service.control_service import ControlError

bp = Blueprint("gtnh_backup", __name__, description="GTNH 备份与恢复")
bp.register_error_handler(ControlError, handle_control_error)
_ERRORS = {
    service.BackupNotConfigured: (
        response.CODE_BACKUP_NOT_CONFIGURED,
        HTTPStatus.SERVICE_UNAVAILABLE,
    ),
    service.BackupNotFound: (response.CODE_BACKUP_NOT_FOUND, HTTPStatus.NOT_FOUND),
    service.BackupConflict: (response.CODE_BACKUP_CONFLICT, HTTPStatus.CONFLICT),
    service.BackupStorageError: (
        response.CODE_BACKUP_STORAGE,
        HTTPStatus.SERVICE_UNAVAILABLE,
    ),
}


@bp.errorhandler(service.BackupError)
def handle_backup_error(ex):
    code, status = _ERRORS[type(ex)]
    return response.fail(str(ex), code=code, http=status)


@bp.before_request
def reject_extra_input():
    if request.endpoint != "gtnh_backup.update_metadata" and request.stream.read(1):
        return response.fail("不接受请求体或重复参数")
    if any(len(v) != 1 for _, v in request.args.lists()):
        return response.fail("不接受请求体或重复参数")
    if request.args and request.endpoint in (
        "gtnh_backup.list_backups",
        "gtnh_backup.history",
        "gtnh_backup.update_metadata",
    ):
        return response.fail("接口不接受参数")


@bp.after_app_request
def disable_cache(result):
    if request.path.startswith("/api/v1/gtnh/backup/"):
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


def _backup():
    return current_app.extensions["gtnh_backup"]


@bp.route("/gtnh/backup/list", methods=["GET"], parameters=TRACE_PARAMETERS)
@_response(BackupListResponseSchema)
def list_backups():
    """同步备份索引，按修改时间倒序返回。文件名仅供展示。"""
    return response.ok(_backup().list_backups())


@bp.route("/gtnh/backup/delete", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(BackupQuerySchema, location="query", unknown=RAISE)
@_response(ApiResponseSchema)
def delete(arguments):
    """永久删除指定的已就绪备份。"""
    _backup().delete(str(arguments["backup_id"]))
    return response.ok(message="已删除备份")


@bp.route("/gtnh/backup/metadata", methods=["PATCH"], parameters=TRACE_PARAMETERS)
@bp.arguments(BackupMetadataUpdateSchema, location="json", unknown=RAISE)
@_response(BackupResponseSchema)
def update_metadata(arguments):
    """更新备份展示名称和描述，不修改原始 ZIP 文件名。"""
    backup_id = str(arguments.pop("backup_id"))
    return response.ok(_backup().update_metadata(backup_id, arguments))


@bp.route("/gtnh/backup/restore", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(BackupQuerySchema, location="query", unknown=RAISE)
@_response(RestoreResponseSchema, HTTPStatus.ACCEPTED)
def restore(arguments):
    """服务移除后恢复指定备份，完成后保持停服，保留原存档。"""
    result = _backup().restore(str(arguments["backup_id"]))
    return response.ok(result, message="已提交恢复操作"), HTTPStatus.ACCEPTED


@bp.route("/gtnh/backup/rollback", methods=["POST"], parameters=TRACE_PARAMETERS)
@bp.arguments(RollbackQuerySchema, location="query", unknown=RAISE)
@_response(RestoreResponseSchema, HTTPStatus.ACCEPTED)
def rollback(arguments):
    """回到指定操作之前的存档，同时保留本次回滚前的进度。"""
    return response.ok(
        _backup().rollback(str(arguments["operation_id"])), message="已提交回滚操作"
    ), HTTPStatus.ACCEPTED


@bp.route("/gtnh/backup/history", methods=["GET"], parameters=TRACE_PARAMETERS)
@_response(BackupHistoryResponseSchema)
def history():
    """按提交时间倒序列出当前游戏目录的任务和回滚点。"""
    return response.ok(_backup().history())


@bp.route("/gtnh/backup/status", methods=["GET"], parameters=TRACE_PARAMETERS)
@bp.arguments(OperationQuerySchema, location="query", unknown=RAISE)
@_response(BackupStatusResponseSchema)
def status(arguments):
    """查询指定或最近一次任务及其回滚点是否可用。"""
    return response.ok(_backup().status(**{k: str(v) for k, v in arguments.items()}))
