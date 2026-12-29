"""只读事件流。"""

from flask import request
from flask_smorest import Blueprint
from marshmallow import RAISE, Schema, fields, validate

from api import dispatch
from common.http import api_response as response
from common.http.schemas import TRACE_ID_HEADERS, TRACE_PARAMETERS, ApiResponseSchema

bp = Blueprint("gtnh_events", __name__, description="业务事件")


class EventQuery(Schema):
    after = fields.Integer(validate=validate.Range(min=0, max=2**63 - 1))
    limit = fields.Integer(load_default=50, validate=validate.Range(min=1, max=100))


class Event(Schema):
    id = fields.Integer(required=True)
    type = fields.String(required=True)
    resource_id = fields.String(required=True)
    created_at = fields.String(required=True)
    payload = fields.Dict(required=True)


class Page(Schema):
    events = fields.List(fields.Nested(Event), required=True)
    stream_id = fields.UUID(required=True)
    next_cursor = fields.Integer(required=True)
    latest = fields.Integer(required=True)
    has_more = fields.Boolean(required=True)
    reset = fields.Boolean(required=True)


class EventResponse(ApiResponseSchema):
    data = fields.Nested(Page, required=True)


@bp.after_app_request
def disable_cache(result):
    if request.path == "/api/v1/events":
        result.cache_control.no_store = True
    return result


@bp.route("/events", methods=["GET"], parameters=TRACE_PARAMETERS)
@bp.arguments(EventQuery, location="query", unknown=RAISE)
@bp.response(200, EventResponse, headers=TRACE_ID_HEADERS)
def read_events(arguments):
    """按递增 ID 读取事件。省略 after 时仅获取当前游标。"""
    if request.stream.read(1) or any(len(v) > 1 for _, v in request.args.lists()):
        return response.fail("不接受请求体或重复参数")
    return response.ok(dispatch("events.list", arguments))
