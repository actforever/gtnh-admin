import json
import runpy
from pathlib import Path

import pytest

import app as app_module
from utils import config

DEFAULT_APP = {"name": "redstinger", "host": "127.0.0.1", "port": 8000}


@pytest.fixture
def config_file(monkeypatch, tmp_path):
    path = tmp_path / "config.yaml"
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    return path


def write_config(path, **overrides):
    path.write_text(json.dumps({"app": {**DEFAULT_APP, **overrides}}), encoding="utf-8")


def test_project_config_path_does_not_follow_working_directory(monkeypatch, tmp_path):
    expected = config.load_config()
    monkeypatch.chdir(tmp_path)
    write_config(tmp_path / "config.yaml", name="wrong working directory", port=9999)
    assert config.CONFIG_PATH == Path(__file__).resolve().parents[1] / "config.yaml"
    assert config.load_config() == expected


def test_missing_file_fails_with_config_error(config_file):
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize("text", ["app: [", "", "[]", "app: []", "app: {}"])
def test_invalid_yaml_or_structure_fails(config_file, text):
    config_file.write_text(text, encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load_config()


def test_yaml_python_object_construction_is_rejected(config_file):
    config_file.write_text(
        "!!python/object/apply:builtins.dict\n"
        "- app:\n"
        "    name: unsafe\n"
        "    host: 127.0.0.1\n"
        "    port: 8000\n",
        encoding="utf-8",
    )
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "   "),
        ("name", 123),
        ("host", ""),
        ("host", None),
        ("host", "127.0.0.1\n"),
        ("port", True),
        ("port", "8000"),
        ("port", 8000.5),
        ("port", 0),
        ("port", 65536),
    ],
)
def test_invalid_app_fields_fail(config_file, field, value):
    write_config(config_file, **{field: value})
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize("field", ["name", "host", "port"])
def test_app_fields_are_required(config_file, field):
    settings = dict(DEFAULT_APP)
    del settings[field]
    config_file.write_text(json.dumps({"app": settings}), encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize("nested", [False, True])
def test_unknown_config_fields_are_rejected(config_file, nested):
    settings = {"app": dict(DEFAULT_APP)}
    target = settings["app"] if nested else settings
    target["typo"] = "unexpected"
    config_file.write_text(json.dumps(settings), encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load_config()


def test_app_uses_configured_name_and_openapi_title(config_file):
    write_config(config_file, name="测试后端", host="127.0.0.2", port=8123)
    application = app_module.create_app()
    assert application.name == "测试后端"
    assert application.config["APP_HOST"] == "127.0.0.2"
    assert application.config["APP_PORT"] == 8123
    spec = application.test_client().get("/openapi.json").get_json()
    assert spec["info"]["title"] == "测试后端"


def test_local_entry_passes_configured_host_and_port(config_file, monkeypatch):
    write_config(config_file, name="local entry", host="127.0.0.2", port=8123)
    calls = []

    def capture_run(application, **kwargs):
        calls.append((application, kwargs))

    monkeypatch.setattr("flask.Flask.run", capture_run)
    runpy.run_path(str(Path(app_module.__file__).resolve()), run_name="__main__")
    assert len(calls) == 1
    application, arguments = calls[0]
    assert application.name == "local entry"
    assert arguments["host"] == "127.0.0.2"
    assert arguments["port"] == 8123
