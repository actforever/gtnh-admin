import json
import runpy
from pathlib import Path

import pytest

import app as app_module
from utils import config

DEFAULT_APP = {"name": "redstinger", "host": "127.0.0.1", "port": 8000}
PROJECT_CONFIG_PATH = config.CONFIG_PATH


def write_config(path, **overrides):
    path.write_text(json.dumps({"app": {**DEFAULT_APP, **overrides}}), encoding="utf-8")


def test_project_config_path_does_not_follow_working_directory(monkeypatch, tmp_path):
    expected = config.load_config()
    monkeypatch.chdir(tmp_path)
    write_config(tmp_path / "config.yaml", name="wrong working directory", port=9999)
    assert PROJECT_CONFIG_PATH == Path(__file__).resolve().parents[1] / "config.yaml"
    assert config.load_config() == expected


def test_missing_file_fails_even_with_complete_environment(config_file, monkeypatch):
    config_file.unlink()
    for name, value in DEFAULT_APP.items():
        monkeypatch.setenv(f"APP_{name.upper()}", str(value))
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize("text", ["app: [", "", "[]", "app: []", "app: null"])
def test_invalid_yaml_or_structure_fails_even_with_environment(
    config_file, monkeypatch, text
):
    for name, value in DEFAULT_APP.items():
        monkeypatch.setenv(f"APP_{name.upper()}", str(value))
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


def test_app_uses_configured_name_and_openapi_title(config_file, monkeypatch):
    write_config(config_file, name="测试后端", host="127.0.0.2", port=8123)
    monkeypatch.setenv("APP_NAME", "环境后端")
    application = app_module.create_app()
    assert application.name == "环境后端"
    assert application.config["APP_HOST"] == "127.0.0.2"
    assert application.config["APP_PORT"] == 8123
    spec = application.test_client().get("/openapi.json").get_json()
    assert spec["info"]["title"] == "环境后端"


def test_local_entry_passes_configured_host_and_port(config_file, monkeypatch):
    write_config(config_file, name="local entry", host="127.0.0.2", port=8123)
    monkeypatch.setenv("APP_HOST", "127.0.0.3")
    monkeypatch.setenv("APP_PORT", "9123")
    calls = []

    def capture_run(application, **kwargs):
        calls.append((application, kwargs))

    monkeypatch.setattr("flask.Flask.run", capture_run)
    runpy.run_path(str(Path(app_module.__file__).resolve()), run_name="__main__")
    assert len(calls) == 1
    application, arguments = calls[0]
    assert application.name == "local entry"
    assert arguments["host"] == "127.0.0.3"
    assert arguments["port"] == 9123


def test_environment_overrides_each_yaml_field(config_file, monkeypatch):
    write_config(config_file, name="yaml app", host="127.0.0.2", port=8123)
    monkeypatch.setenv("APP_NAME", "environment app")
    monkeypatch.setenv("APP_HOST", "0.0.0.0")
    monkeypatch.setenv("APP_PORT", "9123")
    assert config.load_config() == {
        "app": {"name": "environment app", "host": "0.0.0.0", "port": 9123}
    }


def test_partial_environment_keeps_other_yaml_values(config_file, monkeypatch):
    write_config(config_file, name="yaml app", host="127.0.0.2", port=8123)
    monkeypatch.setenv("APP_PORT", "9123")
    assert config.load_config() == {
        "app": {"name": "yaml app", "host": "127.0.0.2", "port": 9123}
    }


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("APP_NAME", ""),
        ("APP_NAME", "   "),
        ("APP_HOST", ""),
        ("APP_HOST", "127.0.0.1\n"),
        ("APP_PORT", ""),
        ("APP_PORT", "wrong"),
        ("APP_PORT", "8000.5"),
        ("APP_PORT", "true"),
        ("APP_PORT", "0"),
        ("APP_PORT", "65536"),
    ],
)
def test_invalid_environment_does_not_fall_back_to_yaml(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(config.ConfigError):
        config.load_config()


def test_valid_environment_replaces_invalid_yaml_field_values(config_file, monkeypatch):
    write_config(config_file, name=123, host=None, port="invalid")
    for name, value in DEFAULT_APP.items():
        monkeypatch.setenv(f"APP_{name.upper()}", str(value))
    assert config.load_config() == {"app": DEFAULT_APP}


@pytest.mark.parametrize("text", ["{}", "app: {}", "app:\n  name: yaml app"])
def test_environment_can_supply_missing_fields(config_file, monkeypatch, text):
    config_file.write_text(text, encoding="utf-8")
    for name, value in DEFAULT_APP.items():
        monkeypatch.setenv(f"APP_{name.upper()}", str(value))
    assert config.load_config() == {"app": DEFAULT_APP}


def test_environment_is_reread_on_each_load(monkeypatch):
    monkeypatch.setenv("APP_PORT", "9123")
    assert config.load_config()["app"]["port"] == 9123
    monkeypatch.setenv("APP_PORT", "9234")
    assert config.load_config()["app"]["port"] == 9234
    monkeypatch.delenv("APP_PORT")
    assert config.load_config()["app"]["port"] == DEFAULT_APP["port"]


def test_unknown_environment_names_do_not_enter_config(monkeypatch):
    monkeypatch.setenv("APP_PORRT", "9123")
    monkeypatch.setenv("APP_DEBUG", "true")
    assert config.load_config() == {"app": DEFAULT_APP}
