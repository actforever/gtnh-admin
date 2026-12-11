import os
from pathlib import Path

import pytest
import yaml

from app import create_app
from utils import config, runtime


@pytest.fixture(autouse=True)
def config_file(monkeypatch, tmp_path_factory):
    for name in tuple(os.environ):
        if name.startswith(("APP_", "GTNH_", "RCON_", "HEALTH_CHECK_")):
            monkeypatch.delenv(name)
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    path = tmp_path_factory.mktemp("config") / "config.yaml"
    settings = yaml.safe_load(example.read_text(encoding="utf-8"))
    settings["gtnh"]["rcon"]["password"] = "test-rcon-password"
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    monkeypatch.setattr(runtime, "RUNTIME_PATH", path.parent / "runtime")
    return path


@pytest.fixture
def app():
    application = create_app()
    application.config.update(TESTING=True)
    return application


@pytest.fixture
def client(app):
    return app.test_client()
