import builtins
import json
import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

import app as app_module
from utils import config

DEFAULT_APP = {"name": "redstinger", "host": "127.0.0.1", "port": 8000}
EXPECTED_APP = {**DEFAULT_APP, "docs": {"enabled": True}}
DEFAULT_RCON = {
    "enabled": True,
    "host": "127.0.0.1",
    "port": 25575,
    "password": "",
    "timeout": 5,
}
PROJECT_CONFIG_PATH = config.CONFIG_PATH


@pytest.fixture(autouse=True)
def disable_unrelated_gtnh(monkeypatch, config_file):
    """这些用例验证 app/RCON/health 配置，不提供 GTNH 驱动参数。"""
    monkeypatch.setenv("GTNH_ENABLED", "false")


@pytest.fixture
def enabled_gtnh(monkeypatch, disable_unrelated_gtnh):
    monkeypatch.setenv("GTNH_ENABLED", "true")
    monkeypatch.setenv("GTNH_CONTROL_DRIVER_CONFIG_CONTAINER_IMAGE", "test")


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
    spec = application.test_client().get("/api/v1/openapi.json").get_json()
    assert spec["info"]["title"] == "环境后端"


def test_local_entry_patches_before_imports_and_serves_configured_address(
    config_file, monkeypatch
):
    write_config(config_file, name="local entry", host="127.0.0.2", port=8123)
    monkeypatch.setenv("APP_HOST", "127.0.0.3")
    monkeypatch.setenv("APP_PORT", "9123")
    events = []
    patch_all = Mock(side_effect=lambda: events.append("patch"))
    server = Mock()
    server.serve_forever.side_effect = lambda: events.append("serve")
    server_factory = Mock(return_value=server)
    monkeypatch.setattr("gevent.monkey.patch_all", patch_all)
    monkeypatch.setattr("gevent.pywsgi.WSGIServer", server_factory)
    original_import = builtins.__import__

    def checked_import(name, *args, **kwargs):
        if name in {
            "flask",
            "flask_smorest",
            "gtnh_admin.api.rcon_api",
            "gevent.pywsgi",
        }:
            assert events == ["patch"]
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", checked_import)
    runpy.run_path(str(Path(app_module.__file__).resolve()), run_name="__main__")
    patch_all.assert_called_once_with()
    server_factory.assert_called_once()
    address, application = server_factory.call_args.args
    assert address == ("127.0.0.3", 9123)
    assert application.name == "local entry"
    assert server_factory.call_args.kwargs == {"spawn": 64}
    server.serve_forever.assert_called_once_with()
    assert events == ["patch", "serve"]


def test_importing_app_does_not_patch_or_start_server(monkeypatch):
    patch_all = Mock()
    server_factory = Mock()
    monkeypatch.setattr("gevent.monkey.patch_all", patch_all)
    monkeypatch.setattr("gevent.pywsgi.WSGIServer", server_factory)
    runpy.run_path(str(Path(app_module.__file__).resolve()), run_name="imported_app")
    patch_all.assert_not_called()
    server_factory.assert_not_called()


def test_environment_overrides_each_yaml_field(config_file, monkeypatch):
    write_config(config_file, name="yaml app", host="127.0.0.2", port=8123)
    monkeypatch.setenv("APP_NAME", "environment app")
    monkeypatch.setenv("APP_HOST", "0.0.0.0")
    monkeypatch.setenv("APP_PORT", "9123")
    assert config.load_config() == {
        "app": {
            **EXPECTED_APP,
            "name": "environment app",
            "host": "0.0.0.0",
            "port": 9123,
        },
        "gtnh": {"enabled": False},
        "health_check": {"enabled": True},
    }


def test_partial_environment_keeps_other_yaml_values(config_file, monkeypatch):
    write_config(config_file, name="yaml app", host="127.0.0.2", port=8123)
    monkeypatch.setenv("APP_PORT", "9123")
    assert config.load_config() == {
        "app": {**EXPECTED_APP, "name": "yaml app", "host": "127.0.0.2", "port": 9123},
        "gtnh": {"enabled": False},
        "health_check": {"enabled": True},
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
    assert config.load_config() == {
        "app": EXPECTED_APP,
        "gtnh": {"enabled": False},
        "health_check": {"enabled": True},
    }


@pytest.mark.parametrize("text", ["{}", "app: {}", "app:\n  name: yaml app"])
def test_environment_can_supply_missing_fields(config_file, monkeypatch, text):
    config_file.write_text(text, encoding="utf-8")
    for name, value in DEFAULT_APP.items():
        monkeypatch.setenv(f"APP_{name.upper()}", str(value))
    assert config.load_config() == {
        "app": EXPECTED_APP,
        "gtnh": {"enabled": False},
        "health_check": {"enabled": True},
    }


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
    monkeypatch.setenv("GTNH_RCON_PORRT", "25576")
    monkeypatch.setenv("GTNH_DEBUG", "true")
    assert config.load_config() == {
        "app": EXPECTED_APP,
        "gtnh": {"enabled": False},
        "health_check": {"enabled": True},
    }


@pytest.mark.parametrize("include_rcon", [False, True])
@pytest.mark.usefixtures("enabled_gtnh")
def test_nested_rcon_defaults(config_file, include_rcon):
    settings = {"app": DEFAULT_APP, "gtnh": {}}
    if include_rcon:
        settings["gtnh"]["rcon"] = {}
    config_file.write_text(json.dumps(settings), encoding="utf-8")
    assert config.load_config()["gtnh"]["rcon"] == DEFAULT_RCON


@pytest.mark.usefixtures("enabled_gtnh")
def test_rcon_yaml_fields_and_partial_environment(config_file, monkeypatch):
    settings = {
        "host": "gtnh.internal",
        "port": 25576,
        "password": "  yaml password  ",
        "timeout": 8,
    }
    config_file.write_text(
        json.dumps({"app": DEFAULT_APP, "gtnh": {"rcon": settings}}), encoding="utf-8"
    )
    assert config.load_config()["gtnh"]["rcon"] == {**DEFAULT_RCON, **settings}
    monkeypatch.setenv("GTNH_RCON_PORT", "25577")
    assert config.load_config()["gtnh"]["rcon"] == {
        **DEFAULT_RCON,
        **settings,
        "port": 25577,
    }


@pytest.mark.usefixtures("enabled_gtnh")
def test_rcon_environment_overrides_invalid_yaml_fields(config_file, monkeypatch):
    invalid = {
        "host": None,
        "port": "invalid",
        "password": [],
        "timeout": False,
    }
    config_file.write_text(
        json.dumps({"app": DEFAULT_APP, "gtnh": {"rcon": invalid}}), encoding="utf-8"
    )
    expected = {
        "host": "gtnh.internal",
        "port": 25576,
        "password": "  environment password  ",
        "timeout": 9,
    }
    for field, value in expected.items():
        monkeypatch.setenv(f"GTNH_RCON_{field.upper()}", str(value))
    assert config.load_config()["gtnh"]["rcon"] == {**DEFAULT_RCON, **expected}


@pytest.mark.usefixtures("enabled_gtnh")
def test_rcon_environment_supplies_missing_section(config_file, monkeypatch):
    write_config(config_file)
    monkeypatch.setenv("GTNH_RCON_PASSWORD", "rcon-password")
    assert config.load_config()["gtnh"]["rcon"] == {
        **DEFAULT_RCON,
        "password": "rcon-password",
    }


@pytest.mark.usefixtures("enabled_gtnh")
def test_empty_environment_password_overrides_yaml(config_file, monkeypatch):
    config_file.write_text(
        json.dumps(
            {
                "app": DEFAULT_APP,
                "gtnh": {"rcon": {"password": "yaml-password"}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GTNH_RCON_PASSWORD", "")
    assert config.load_config()["gtnh"]["rcon"] == DEFAULT_RCON


@pytest.mark.parametrize("value", [None, [], "invalid", True])
@pytest.mark.usefixtures("enabled_gtnh")
def test_rcon_requires_mapping_even_with_environment(config_file, monkeypatch, value):
    config_file.write_text(
        json.dumps({"app": DEFAULT_APP, "gtnh": {"rcon": value}}), encoding="utf-8"
    )
    for field, default in DEFAULT_RCON.items():
        monkeypatch.setenv(f"GTNH_RCON_{field.upper()}", str(default))
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("host", ""),
        ("host", "localhost\n"),
        ("host", None),
        ("port", True),
        ("port", "25575"),
        ("port", 25575.5),
        ("port", 0),
        ("port", 65536),
        ("timeout", True),
        ("timeout", "5"),
        ("timeout", 1.5),
        ("timeout", 0),
        ("timeout", -1),
        ("password", None),
        ("password", 123),
        ("unknown", "unexpected"),
    ],
)
@pytest.mark.usefixtures("enabled_gtnh")
def test_invalid_gtnh_yaml_fields_fail(config_file, field, value):
    config_file.write_text(
        json.dumps({"app": DEFAULT_APP, "gtnh": {"rcon": {field: value}}}),
        encoding="utf-8",
    )
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("GTNH_RCON_HOST", ""),
        ("GTNH_RCON_HOST", "localhost\n"),
        ("GTNH_RCON_PORT", ""),
        ("GTNH_RCON_PORT", "invalid"),
        ("GTNH_RCON_PORT", "25575.5"),
        ("GTNH_RCON_PORT", "0"),
        ("GTNH_RCON_PORT", "65536"),
        ("GTNH_RCON_TIMEOUT", ""),
        ("GTNH_RCON_TIMEOUT", "true"),
        ("GTNH_RCON_TIMEOUT", "1.5"),
        ("GTNH_RCON_TIMEOUT", "0"),
        ("GTNH_RCON_TIMEOUT", "-1"),
    ],
)
@pytest.mark.usefixtures("enabled_gtnh")
def test_invalid_gtnh_environment_does_not_fall_back(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.usefixtures("enabled_gtnh")
def test_rcon_environment_is_reread_on_each_load(monkeypatch):
    monkeypatch.setenv("GTNH_RCON_PASSWORD", "first-password")
    assert config.load_config()["gtnh"]["rcon"]["password"] == "first-password"
    monkeypatch.setenv("GTNH_RCON_PASSWORD", "")
    assert config.load_config()["gtnh"]["rcon"]["password"] == ""
    monkeypatch.delenv("GTNH_RCON_PASSWORD")
    assert config.load_config()["gtnh"]["rcon"]["password"] == DEFAULT_RCON["password"]


@pytest.mark.parametrize("include_docs", [False, True])
def test_missing_or_empty_docs_defaults_to_enabled(config_file, include_docs):
    write_config(config_file, **({"docs": {}} if include_docs else {}))
    assert config.load_config()["app"] == EXPECTED_APP


@pytest.mark.parametrize("enabled", [False, True])
def test_docs_enabled_accepts_yaml_booleans(config_file, enabled):
    write_config(config_file, docs={"enabled": enabled})
    assert config.load_config()["app"]["docs"]["enabled"] is enabled


@pytest.mark.parametrize("value", [0, 1, 1.0, "true", "false", None, [], {}])
def test_docs_enabled_rejects_non_boolean_yaml(config_file, value):
    write_config(config_file, docs={"enabled": value})
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize("value", [None, False, [], "invalid", 0])
def test_docs_requires_mapping_even_with_environment(config_file, monkeypatch, value):
    write_config(config_file, docs=value)
    monkeypatch.setenv("APP_DOCS_ENABLED", "true")
    with pytest.raises(config.ConfigError):
        config.load_config()


def test_unknown_docs_fields_are_rejected(config_file):
    write_config(config_file, docs={"enabeld": False})
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize(
    ("yaml_enabled", "env_value", "expected"),
    [
        (False, "true", True),
        (True, "false", False),
        (False, "TRUE", True),
        (True, "FaLsE", False),
    ],
)
def test_docs_environment_overrides_yaml(
    config_file, monkeypatch, yaml_enabled, env_value, expected
):
    write_config(config_file, docs={"enabled": yaml_enabled})
    monkeypatch.setenv("APP_DOCS_ENABLED", env_value)
    assert config.load_config()["app"]["docs"]["enabled"] is expected


def test_docs_environment_can_replace_invalid_yaml_value(config_file, monkeypatch):
    write_config(config_file, docs={"enabled": "invalid"})
    monkeypatch.setenv("APP_DOCS_ENABLED", "false")
    assert config.load_config()["app"]["docs"]["enabled"] is False


@pytest.mark.parametrize("value", ["1", "0", "yes", "no", "", " ", " true", "false "])
def test_invalid_docs_environment_does_not_fall_back(config_file, monkeypatch, value):
    write_config(config_file, docs={"enabled": True})
    monkeypatch.setenv("APP_DOCS_ENABLED", value)
    with pytest.raises(config.ConfigError):
        config.load_config()


def test_docs_environment_supplies_missing_section(config_file, monkeypatch):
    write_config(config_file)
    monkeypatch.setenv("APP_DOCS_ENABLED", "false")
    assert config.load_config()["app"]["docs"] == {"enabled": False}


def module_document(section, value):
    nested = {"gtnh": {"rcon": value}} if section == "rcon" else {section: value}
    return json.dumps({"app": DEFAULT_APP, **nested})


def module_settings(section):
    settings = config.load_config()
    return settings["gtnh"]["rcon"] if section == "rcon" else settings[section]


def module_switch(section):
    return "GTNH_RCON_ENABLED" if section == "rcon" else "HEALTH_CHECK_ENABLED"


@pytest.mark.usefixtures("enabled_gtnh")
@pytest.mark.parametrize("section", ["rcon", "health_check"])
@pytest.mark.parametrize("enabled", [False, True])
def test_modules_accept_yaml_boolean_switches(config_file, section, enabled):
    config_file.write_text(
        module_document(section, {"enabled": enabled}),
        encoding="utf-8",
    )
    settings = module_settings(section)
    assert settings["enabled"] is enabled
    if not enabled:
        assert settings == {"enabled": False}


@pytest.mark.usefixtures("enabled_gtnh")
@pytest.mark.parametrize("section", ["rcon", "health_check"])
@pytest.mark.parametrize("value", [0, 1, "true", "false", None, [], {}])
def test_module_switches_reject_non_boolean_yaml(config_file, section, value):
    config_file.write_text(
        module_document(section, {"enabled": value}),
        encoding="utf-8",
    )
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.usefixtures("enabled_gtnh")
@pytest.mark.parametrize("section", ["rcon", "health_check"])
@pytest.mark.parametrize("value", [None, False, [], "invalid"])
def test_disabled_module_still_requires_mapping(
    config_file, monkeypatch, section, value
):
    config_file.write_text(module_document(section, value), encoding="utf-8")
    monkeypatch.setenv(module_switch(section), "false")
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.usefixtures("enabled_gtnh")
@pytest.mark.parametrize("section", ["rcon", "health_check"])
@pytest.mark.parametrize("enabled", [False, True])
def test_module_environment_overrides_yaml_in_both_directions(
    config_file, monkeypatch, section, enabled
):
    config_file.write_text(
        module_document(section, {"enabled": not enabled}),
        encoding="utf-8",
    )
    monkeypatch.setenv(module_switch(section), "TrUe" if enabled else "FaLsE")
    assert module_settings(section)["enabled"] is enabled


@pytest.mark.usefixtures("enabled_gtnh")
@pytest.mark.parametrize("section", ["rcon", "health_check"])
def test_valid_environment_replaces_invalid_yaml_module_switch(
    config_file, monkeypatch, section
):
    config_file.write_text(
        module_document(section, {"enabled": "invalid"}),
        encoding="utf-8",
    )
    monkeypatch.setenv(module_switch(section), "false")
    assert module_settings(section) == {"enabled": False}


@pytest.mark.usefixtures("enabled_gtnh")
@pytest.mark.parametrize("section", ["rcon", "health_check"])
@pytest.mark.parametrize("value", ["", "0", "1", "yes", " true", "false "])
def test_bad_environment_switch_is_rejected_even_when_yaml_disables_module(
    config_file, monkeypatch, section, value
):
    config_file.write_text(
        module_document(section, {"enabled": False}),
        encoding="utf-8",
    )
    monkeypatch.setenv(module_switch(section), value)
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.usefixtures("enabled_gtnh")
@pytest.mark.parametrize("section", ["rcon", "health_check"])
def test_disabled_module_ignores_unknown_fields_but_enabling_rejects_them(
    config_file, monkeypatch, section
):
    config_file.write_text(
        module_document(section, {"enabled": False, "unknown": "bad"}),
        encoding="utf-8",
    )
    assert module_settings(section) == {"enabled": False}
    monkeypatch.setenv(module_switch(section), "true")
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.usefixtures("enabled_gtnh")
def test_disabling_rcon_skips_invalid_business_yaml_and_environment(
    config_file, monkeypatch
):
    config_file.write_text(
        json.dumps(
            {
                "app": DEFAULT_APP,
                "gtnh": {
                    "rcon": {
                        "enabled": True,
                        "host": None,
                        "port": "invalid",
                        "password": [],
                        "timeout": False,
                        "unknown": "ignored",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GTNH_RCON_ENABLED", "false")
    monkeypatch.setenv("GTNH_RCON_HOST", "")
    monkeypatch.setenv("GTNH_RCON_PORT", "not an integer")
    monkeypatch.setenv("GTNH_RCON_TIMEOUT", "not an integer")
    assert config.load_config()["gtnh"]["rcon"] == {"enabled": False}


def test_top_level_rcon_is_no_longer_valid(config_file, monkeypatch):
    config_file.write_text(
        json.dumps({"app": DEFAULT_APP, "rcon": {"enabled": False}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("RCON_ENABLED", "false")
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize("invalid_environment", [False, True])
@pytest.mark.usefixtures("enabled_gtnh")
def test_enabling_rcon_restores_business_validation(
    config_file, monkeypatch, invalid_environment
):
    settings = {"enabled": False}
    if invalid_environment:
        monkeypatch.setenv("GTNH_RCON_PORT", "not an integer")
    else:
        settings["port"] = "invalid"
    config_file.write_text(
        json.dumps({"app": DEFAULT_APP, "gtnh": {"rcon": settings}}), encoding="utf-8"
    )
    assert config.load_config()["gtnh"]["rcon"] == {"enabled": False}
    monkeypatch.setenv("GTNH_RCON_ENABLED", "true")
    with pytest.raises(config.ConfigError):
        config.load_config()


@pytest.mark.parametrize("problem", ["yaml", "app", "top_level"])
def test_disabled_modules_do_not_skip_global_validation(
    config_file, monkeypatch, problem
):
    monkeypatch.setenv("GTNH_RCON_ENABLED", "false")
    monkeypatch.setenv("HEALTH_CHECK_ENABLED", "false")
    settings = {"app": dict(DEFAULT_APP)}
    if problem == "app":
        settings["app"]["port"] = "invalid"
    elif problem == "top_level":
        settings["unknown"] = {}
    text = "app: [" if problem == "yaml" else json.dumps(settings)
    config_file.write_text(text, encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load_config()
