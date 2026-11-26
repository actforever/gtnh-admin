from pathlib import Path

import pytest

from app import create_app
from utils import config


@pytest.fixture(autouse=True)
def config_file(monkeypatch, tmp_path_factory):
    for name in ("APP_NAME", "APP_HOST", "APP_PORT"):
        monkeypatch.delenv(name, raising=False)
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    path = tmp_path_factory.mktemp("config") / "config.yaml"
    path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    return path


@pytest.fixture
def app():
    application = create_app()
    application.config.update(TESTING=True)
    return application


@pytest.fixture
def client(app):
    return app.test_client()
