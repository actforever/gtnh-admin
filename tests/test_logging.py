import logging
from datetime import date

import pytest

from app import create_app
from utils.log import configure_logging, log
from utils.logger import TraceFormatter


@pytest.fixture(autouse=True)
def isolate_logging(monkeypatch, tmp_path):
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("LOG_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    previous_handlers = list(log.handlers)
    monkeypatch.setattr("utils.log._handlers", [])
    previous_level, previous_propagate = log.level, log.propagate
    for handler in previous_handlers:
        log.removeHandler(handler)
    yield
    for handler in list(log.handlers):
        log.removeHandler(handler)
        handler.close()
    for handler in previous_handlers:
        log.addHandler(handler)
    log.setLevel(previous_level)
    log.propagate = previous_propagate


def test_default_logs_to_stderr_without_creating_files(capsys, tmp_path):
    configure_logging()
    log.info("console only")
    output = capsys.readouterr()
    assert "console only" in output.err
    assert "trace_id:-" in output.err
    assert output.out == ""
    assert list(tmp_path.iterdir()) == []


def test_formatter_keeps_dictionary_record_unchanged():
    payload = {"message": "中文", "date": date(2026, 11, 26)}
    record = logging.LogRecord("example", logging.INFO, __file__, 1, payload, (), None)
    output = TraceFormatter().format(record)
    assert '"message": "中文"' in output
    assert '"date": "2026-11-26"' in output
    assert record.msg is payload
    assert record.args == ()
    assert not hasattr(record, "trace_id")


def test_lazy_messages_caller_and_exception_stacks(capsys):
    configure_logging()

    class NotFormatted:
        def __str__(self):
            raise AssertionError("disabled debug message was formatted")

    log.debug("disabled %s", NotFormatted())
    log.info("lazy %s %d", "中文", 7)
    log.info({"event": "字典消息"})
    log.info("current stack", stack_info=True)
    try:
        raise ValueError("logging test failure")
    except ValueError:
        log.exception("operation failed")

    output = capsys.readouterr().err
    assert "lazy 中文 7" in output
    assert '"event": "字典消息"' in output
    assert "test_logging.py" in output
    assert "test_lazy_messages_caller_and_exception_stacks" in output
    assert "Stack (most recent call last):" in output
    assert "Traceback (most recent call last):" in output
    assert "ValueError: logging test failure" in output


def test_reconfiguration_does_not_duplicate_or_remove_other_handlers(capsys):
    root = logging.getLogger()
    third_party = logging.getLogger("logging-test-third-party")
    root_handler, third_party_handler = logging.NullHandler(), logging.NullHandler()
    external_handler = logging.NullHandler()
    root.addHandler(root_handler)
    third_party.addHandler(third_party_handler)
    log.addHandler(external_handler)
    try:
        configure_logging()
        configure_logging()
        log.info("one record only")
        assert capsys.readouterr().err.count("one record only") == 1
        assert root_handler in root.handlers
        assert third_party_handler in third_party.handlers
        assert external_handler in log.handlers
    finally:
        root.removeHandler(root_handler)
        third_party.removeHandler(third_party_handler)
        root_handler.close()
        third_party_handler.close()


def test_request_logs_match_response_trace_ids(capsys, monkeypatch):
    def logged_status():
        log.info("health request")
        return {"status": "ok"}

    monkeypatch.setattr("health_check.service.get_status", logged_status)
    client = create_app().test_client()
    traces = []
    for incoming in (None, "upstream-A_1", "upstream-B.2", "bad|forged"):
        headers = {"X-Trace-ID": incoming} if incoming is not None else {}
        response = client.get("/api/v1/health", headers=headers)
        trace_id = response.headers["X-Trace-ID"]
        assert "trace_id" not in response.get_json()
        output = capsys.readouterr().err
        assert output.count("health request") == 1
        assert f"trace_id:{trace_id}|" in output
        if incoming in ("upstream-A_1", "upstream-B.2"):
            assert trace_id == incoming
        elif incoming is not None:
            assert trace_id != incoming
            assert incoming not in output
        traces.append(trace_id)
    assert len(set(traces)) == len(traces)


def test_flask_unhandled_exception_logs_stack_and_response_trace(capsys, monkeypatch):
    def broken_status():
        raise RuntimeError("private logging failure")

    monkeypatch.setattr("health_check.service.get_status", broken_status)
    app = create_app()
    app.config.update(TESTING=True, PROPAGATE_EXCEPTIONS=False)
    response = app.test_client().get(
        "/api/v1/health", headers={"X-Trace-ID": "upstream-error-500"}
    )
    output = capsys.readouterr().err
    assert response.status_code == 500
    assert "Traceback (most recent call last):" in output
    assert output.count("RuntimeError: private logging failure") == 1
    assert response.headers["X-Trace-ID"] == "upstream-error-500"
    assert "trace_id:upstream-error-500|" in output
    assert "trace_id" not in response.get_json()
    assert "private logging failure" not in response.get_data(as_text=True)


def test_configured_files_split_error_levels(capsys, monkeypatch, tmp_path):
    log_dir = tmp_path / "logs"
    monkeypatch.setenv("LOG_DIR", str(log_dir))
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    configure_logging()
    log.debug("debug record")
    log.info("中文 info record")
    log.warning("warning record")
    log.error("error record")
    log.critical("critical record")
    for handler in log.handlers:
        handler.flush()

    general = (log_dir / "default.log").read_text(encoding="utf-8")
    errors = (log_dir / "error.log").read_text(encoding="utf-8")
    for message in ("debug record", "中文 info record", "warning record"):
        assert message in general
        assert message not in errors
    for message in ("error record", "critical record"):
        assert message in general
        assert message in errors
    assert "中文 info record" in capsys.readouterr().err


def test_invalid_level_fails_visibly(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "VERBOSE")
    with pytest.raises(ValueError):
        configure_logging()


def test_file_in_place_of_log_directory_fails_visibly(monkeypatch, tmp_path):
    occupied = tmp_path / "occupied"
    occupied.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("LOG_DIR", str(occupied))
    with pytest.raises(OSError):
        configure_logging()


def test_directory_in_place_of_log_file_fails_at_startup(monkeypatch, tmp_path):
    log_dir = tmp_path / "logs"
    (log_dir / "default.log").mkdir(parents=True)
    monkeypatch.setenv("LOG_DIR", str(log_dir))
    with pytest.raises(OSError):
        configure_logging()
