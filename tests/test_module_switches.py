"""业务模块开关和延迟导入；所有应用都使用临时配置。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import create_app

APP_SETTINGS = {"name": "module-test", "host": "127.0.0.1", "port": 8000}
RCON_PATH = "/api/v1/gtnh/rcon/list"
HEALTH_PATH = "/api/v1/health"


@pytest.fixture(autouse=True)
def isolated_module_environment(monkeypatch, config_file):
    for name in tuple(os.environ):
        if name.startswith(("APP_", "GTNH_", "RCON_", "HEALTH_CHECK_", "LOG_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("LOG_DIR", "")
    monkeypatch.setenv("LOG_LEVEL", "ERROR")


def write_config(path, *, gtnh=True, rcon=True, health=True, docs=True):
    path.write_text(
        json.dumps(
            {
                "app": {**APP_SETTINGS, "docs": {"enabled": docs}},
                "gtnh": {
                    "enabled": gtnh,
                    "rcon": {"enabled": rcon},
                    "control": {"driver": {"config": {"container": {"image": "test"}}}},
                },
                "health_check": {"enabled": health},
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("environment_name", "disabled_path", "other_path", "other_status"),
    [
        ("GTNH_RCON_ENABLED", RCON_PATH, HEALTH_PATH, 200),
        ("HEALTH_CHECK_ENABLED", HEALTH_PATH, RCON_PATH, 503),
    ],
)
def test_environment_disables_only_requested_module(
    config_file, monkeypatch, environment_name, disabled_path, other_path, other_status
):
    write_config(config_file)
    monkeypatch.setenv(environment_name, "false")
    application = create_app()
    client = application.test_client()
    response = client.get(disabled_path, headers={"X-Trace-ID": "disabled-module"})
    assert response.status_code == 404
    assert response.headers["X-Trace-ID"] == "disabled-module"
    assert response.json["code"] == 404
    assert client.get(other_path).status_code == other_status
    paths = client.get("/api/v1/openapi.json").json["paths"]
    assert disabled_path not in paths
    assert other_path in paths
    if environment_name == "GTNH_RCON_ENABLED":
        assert not any(path.startswith("/api/v1/gtnh/rcon/") for path in paths)
        assert application.config["GTNH"]["rcon"] == {"enabled": False}
        assert "gtnh_rcon" not in application.blueprints
        assert "Cache-Control" not in response.headers
    else:
        assert "health_check" not in application.blueprints


def test_environment_can_reenable_modules_disabled_in_file(config_file, monkeypatch):
    write_config(config_file, rcon=False, health=False)
    monkeypatch.setenv("GTNH_RCON_ENABLED", "TRUE")
    monkeypatch.setenv("HEALTH_CHECK_ENABLED", "True")
    client = create_app().test_client()
    assert client.get(HEALTH_PATH).status_code == 200
    assert client.get(RCON_PATH).status_code == 503
    paths = client.get("/api/v1/openapi.json").json["paths"]
    assert HEALTH_PATH in paths and RCON_PATH in paths


@pytest.mark.parametrize("docs", [False, True])
def test_all_business_modules_can_be_disabled_independently_of_docs(config_file, docs):
    write_config(config_file, gtnh=False, rcon=False, health=False, docs=docs)
    application = create_app()
    client = application.test_client()
    assert "GTNH" not in application.config
    assert "gtnh_rcon" not in application.blueprints
    assert "health_check" not in application.blueprints
    for path in (HEALTH_PATH, RCON_PATH):
        assert client.get(path).status_code == 404
    expected = 200 if docs else 404
    assert client.get("/docs").status_code == expected
    spec = client.get("/api/v1/openapi.json")
    assert spec.status_code == expected
    if docs:
        assert spec.json["paths"] == {}


def test_module_registrations_and_hooks_do_not_leak_between_apps(config_file):
    write_config(config_file, health=False)
    rcon_application = create_app()
    write_config(config_file, rcon=False)
    health_application = create_app()
    write_config(config_file)
    both_application = create_app()

    for application, health_status, rcon_status in (
        (rcon_application, 404, 503),
        (health_application, 200, 404),
        (both_application, 200, 503),
        (rcon_application, 404, 503),
    ):
        client = application.test_client()
        assert client.get(HEALTH_PATH).status_code == health_status
        response = client.get(RCON_PATH)
        assert response.status_code == rcon_status
        if rcon_status == 503:
            assert response.headers["Cache-Control"] == "no-store"
        else:
            assert "Cache-Control" not in response.headers
        paths = client.get("/api/v1/openapi.json").json["paths"]
        assert (HEALTH_PATH in paths) == (health_status == 200)
        assert (RCON_PATH in paths) == (rcon_status == 503)


_IMPORT_PROBE = r"""
import importlib.abc
import json
import sys
from pathlib import Path

disabled = json.loads(sys.argv[2])
prefixes = ["docker", "gtnh_admin"] if "gtnh" in disabled else []
if "rcon" in disabled:
    prefixes.extend(
        ("gtnh_admin.api.rcon_api", "gtnh_admin.service.rcon_service", "mctools")
    )
if "health_check" in disabled:
    prefixes.append("health_check")
attempted_imports = []


class BlockDisabledImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == prefix or fullname.startswith(prefix + ".")
               for prefix in prefixes):
            attempted_imports.append(fullname)
            raise AssertionError("Disabled module was imported: " + fullname)
        return None


sys.meta_path.insert(0, BlockDisabledImports())
from utils import config, runtime
runtime.RUNTIME_PATH = Path(sys.argv[1]).parent / "runtime"
config.CONFIG_PATH = Path(sys.argv[1])
from app import create_app

application = create_app()
client = application.test_client()
spec = client.get("/api/v1/openapi.json")
assert spec.status_code == 200
paths = spec.json["paths"]
if "rcon" in disabled:
    if "gtnh" not in disabled:
        assert application.config["GTNH"]["rcon"] == {"enabled": False}
    assert "gtnh_rcon" not in application.blueprints
    assert not any(path.startswith("/api/v1/gtnh/rcon/") for path in paths)
    response = client.get("/api/v1/gtnh/rcon/list", headers={"X-Trace-ID": "disabled"})
    assert response.status_code == 404
    assert response.headers["X-Trace-ID"] == "disabled"
    assert "Cache-Control" not in response.headers
else:
    assert "/api/v1/gtnh/rcon/list" in paths
if "health_check" in disabled:
    assert "health_check" not in application.blueprints
    assert "/api/v1/health" not in paths
    assert client.get("/api/v1/health").status_code == 404
else:
    assert client.get("/api/v1/health").status_code == 200
if "gtnh" in disabled and "health_check" in disabled:
    assert paths == {}
if "gtnh" in disabled:
    assert "gtnh_control" not in application.extensions
    assert not (runtime.RUNTIME_PATH / "gtnh").exists()
assert attempted_imports == []
assert not any(
    name == prefix or name.startswith(prefix + ".")
    for name in sys.modules for prefix in prefixes
)
print(json.dumps({"disabled": disabled, "import_attempts": attempted_imports}))
"""


@pytest.mark.parametrize(
    "disabled", [["rcon"], ["health_check"], ["gtnh", "rcon", "health_check"]]
)
def test_disabled_modules_are_not_imported_in_a_fresh_process(tmp_path, disabled):
    project_root = Path(__file__).resolve().parents[1]
    path = tmp_path / "module-config.yaml"
    write_config(
        path,
        gtnh="gtnh" not in disabled,
        rcon="rcon" not in disabled,
        health="health_check" not in disabled,
    )
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("APP_", "GTNH_", "RCON_", "HEALTH_CHECK_", "LOG_"))
    }
    environment.update(
        PYTHONPATH=str(project_root / "src"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        LOG_DIR="",
        LOG_LEVEL="ERROR",
    )
    if "rcon" in disabled:
        document = json.loads(path.read_text(encoding="utf-8"))
        document["gtnh"]["rcon"].update(
            host=None, port=[], password=False, timeout="invalid"
        )
        path.write_text(json.dumps(document), encoding="utf-8")
        environment.update(GTNH_RCON_PORT="invalid", GTNH_RCON_TIMEOUT="invalid")
    result = subprocess.run(
        [sys.executable, "-B", "-c", _IMPORT_PROBE, str(path), json.dumps(disabled)],
        cwd=project_root,
        env=environment,
        text=True,
        capture_output=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {"disabled": disabled, "import_attempts": []}
