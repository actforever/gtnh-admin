from uuid import UUID

import pytest
from flask import request

from utils.trace_context import get_trace_id


@pytest.mark.parametrize("incoming", ["a", "0", "A9._-trace", "A" + "._-" * 42 + "z"])
def test_valid_incoming_trace_ids_are_preserved(client, incoming):
    response = client.get("/api/v1/health", headers={"x-trace-id": incoming})
    assert response.headers["X-Trace-ID"] == incoming
    assert "trace_id" not in response.get_json()


@pytest.mark.parametrize(
    "incoming",
    [
        "",
        "A" * 129,
        ".trace",
        "_trace",
        "-trace",
        " leading",
        "trailing ",
        "two words",
        "tab\tid",
        "first,second",
        "bad|field",
        "中文",
    ],
)
def test_invalid_incoming_trace_ids_are_replaced(client, incoming):
    response = client.get("/api/v1/health", headers={"X-Trace-ID": incoming})
    trace_id = response.headers["X-Trace-ID"]
    assert trace_id != incoming
    assert UUID(trace_id).hex == trace_id
    assert "trace_id" not in response.get_json()


@pytest.mark.parametrize("incoming", [None, "upstream-stable"])
def test_request_trace_id_is_stable_after_first_read(app, incoming):
    headers = {"X-Trace-ID": incoming} if incoming is not None else {}
    with app.test_request_context(headers=headers):
        first = get_trace_id()
        request.environ["HTTP_X_TRACE_ID"] = "changed-after-first-read"
        assert get_trace_id() == first
        if incoming is not None:
            assert first == incoming
        else:
            assert UUID(first).hex == first


def test_trace_ids_are_isolated_when_app_context_is_reused(app):
    with app.app_context():
        with app.test_request_context(headers={"X-Trace-ID": "first-request"}):
            assert get_trace_id() == "first-request"
        with app.test_request_context(headers={"X-Trace-ID": "second-request"}):
            assert get_trace_id() == "second-request"
        with app.test_request_context():
            first_generated = get_trace_id()
        with app.test_request_context():
            second_generated = get_trace_id()
    assert UUID(first_generated).hex == first_generated
    assert UUID(second_generated).hex == second_generated
    assert first_generated != second_generated


def test_calls_without_request_context_get_independent_ids():
    first, second = get_trace_id(), get_trace_id()
    assert UUID(first).hex == first
    assert UUID(second).hex == second
    assert first != second


def test_response_trace_id_can_be_forwarded_to_another_client(app):
    upstream, downstream = app.test_client(), app.test_client()
    first = upstream.get("/api/v1/health")
    second = downstream.get(
        "/api/v1/health", headers={"X-Trace-ID": first.headers["X-Trace-ID"]}
    )
    assert second.headers["X-Trace-ID"] == first.headers["X-Trace-ID"]
    assert "trace_id" not in first.get_json()
    assert "trace_id" not in second.get_json()
