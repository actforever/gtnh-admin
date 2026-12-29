"""真实临时 ZIP、SQLite 和目录切换，控制器只使用模拟状态。"""

import errno
import json
import os
import sqlite3
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import gevent
import pytest
import yaml

import model
import schemas
from app import create_app
from service import control_service as control
from service import snapshot_files as files
from service import snapshot_service as service
from utils import runtime
from utils.config import ConfigError, load_config

BASE = "/api/v1/snapshot"
NAME = "2026-11-26-12-03-59.zip"


def archive(path, world=b"new", extra=None, prospecting=True):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("World/level.dat", world)
        if prospecting:
            z.writestr("visualprospecting/server/data", world)
        z.writestr("config/ignored", b"ignore")
        if extra is not None:
            z.writestr(extra, b"extra")


def check_world(server, expected):
    assert (server / "World/level.dat").read_bytes() == expected
    assert (server / "visualprospecting/server/data").read_bytes() == expected


@pytest.fixture
def site(monkeypatch, tmp_path):
    server = tmp_path / "server"
    folder = server / "backups"
    folder.mkdir(parents=True)
    (server / "World").mkdir()
    (server / "visualprospecting/server").mkdir(parents=True)
    (server / "World/level.dat").write_bytes(b"old")
    (server / "World/obsolete").touch()
    (server / "visualprospecting/server/data").write_bytes(b"old")
    path = folder / NAME
    archive(path)
    monkeypatch.setenv("GTNH_SNAPSHOT_SERVER_DIR", str(server))
    monkeypatch.setattr(
        control.DockerGTNHControl, "iter_stdout", lambda self, since: iter(())
    )
    app = create_app()
    app.testing = True
    snapshot = app.extensions["core"].snapshot
    monkeypatch.setattr(
        snapshot.control, "maintenance_service_state", lambda: "stopped"
    )
    client = app.test_client()
    item = client.get(BASE + "/list").json["data"]["snapshots"][0]
    assert item["status"] == "ready"
    result = SimpleNamespace(
        server=server,
        folder=folder,
        path=path,
        client=client,
        service=snapshot,
        workspace=snapshot.workspace,
        id=item["id"],
    )
    yield result
    if snapshot.task:
        snapshot.task.get(timeout=5)


def directory_ids(site):
    return {
        i["id"]
        for i in site.service.list_snapshots()["snapshots"]
        if i["kind"] == "directory"
    }


def submit(site, action="restore", **query):
    if action == "restore" and "target" not in query:
        query.setdefault("snapshot_id", site.id)
    return site.client.post(BASE + "/" + action, query_string=query)


def finish(site, action="restore", **query):
    response = submit(site, action, **query)
    assert response.status_code == 202, response.json
    assert schemas.RestoreResponseSchema().validate(response.json) == {}
    op = response.json["data"]["operation_id"]
    site.service.task.get(timeout=5)
    status = site.client.get(BASE + "/status", query_string={"operation_id": op})
    assert status.status_code == 200
    assert schemas.SnapshotStatusResponseSchema().validate(status.json) == {}
    return status.json["data"]


def test_configuration_defaults_overrides_and_switch(
    config_file, monkeypatch, tmp_path
):
    cfg = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    del cfg["gtnh"]["snapshot"]
    config_file.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert load_config()["gtnh"]["snapshot"]["server_dir"] == ""
    client = create_app().test_client()
    assert client.get(BASE + "/list").json["code"] == 1201
    assert (runtime.RUNTIME_PATH / "gtnh/data.db").is_file()
    cfg["gtnh"]["snapshot"] = {"server_dir": "../relative"}
    config_file.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    with pytest.raises(ConfigError, match="server_dir"):
        load_config()
    monkeypatch.setenv("GTNH_SNAPSHOT_SERVER_DIR", str(tmp_path))
    assert load_config()["gtnh"]["snapshot"]["server_dir"] == str(tmp_path)
    monkeypatch.setenv("GTNH_SNAPSHOT_SERVER_DIR", "relative")
    with pytest.raises(ConfigError):
        load_config()
    monkeypatch.setenv("GTNH_ENABLED", "false")
    client = create_app().test_client()
    assert client.get(BASE + "/list").status_code == 404
    spec = client.get("/api/v1/openapi.json").json["paths"]
    assert not any(p.startswith(BASE) for p in spec)
    assert "/api/v1/snapshot/create" not in spec


def test_batch_delete_mixed_snapshots(site):
    op = finish(site)["operation_id"]
    response = submit(site, "delete", snapshot_id=[site.id, op])
    assert response.status_code == 200 and "2 个快照" in response.json["message"]
    assert not site.path.exists() and not directory_ids(site)
    check_world(site.server, b"new")


def test_batch_delete_preflight(site):
    for other, code in (
        ("bad", 422),
        (site.id.replace("-", ""), 400),
        (str(uuid4()), 1202),
    ):
        assert submit(site, "delete", snapshot_id=[site.id, other]).json["code"] == code
        assert site.path.exists()
    op = finish(site)["operation_id"]
    assert submit(site, "restore", snapshot_id=[site.id, op]).status_code == 400
    (site.service.root / "directories" / op / "extra").touch()
    assert submit(site, "delete", snapshot_id=[site.id, op]).json["code"] == 1202
    assert site.path.exists()


def test_batch_delete_io_failure_stops_at_failed_item(site, monkeypatch):
    first = finish(site)["operation_id"]
    last = finish(site)["operation_id"]

    def denied(*args):
        raise PermissionError("private")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", denied)
        response = submit(site, "delete", snapshot_id=[first, site.id, last])
    assert (
        response.status_code == 200
        and response.json["code"] == 1204
        and "1/3" in response.json["message"]
    )
    assert "private" not in response.text
    assert site.path.exists() and directory_ids(site) == {last}


def test_list_and_delete_with_persistent_ids(site):
    assert (site.workspace / "data.db").is_file()
    assert not (site.server / ".gtnh-admin").exists()
    (site.folder / "ignored.txt").touch()
    (site.folder / "fake.zip").mkdir()
    other = site.folder / "2026-12-02-23-57-20.zip"
    archive(other)
    os.utime(other, (time.time() + 10,) * 2)
    client = create_app().test_client()
    result = client.get(BASE + "/list", headers={"X-Trace-ID": "snapshot-check"})
    assert result.headers["X-Trace-ID"] == "snapshot-check"
    assert result.headers["Cache-Control"] == "no-store"
    assert schemas.SnapshotListResponseSchema().validate(result.json) == {}
    first, second = result.json["data"]["snapshots"]
    assert first["filename"] == other.name
    assert second["filename"] == NAME and second["id"] == site.id
    assert second["size"] == site.path.stat().st_size
    assert second["display_name"] == NAME.removesuffix(".zip")
    assert second["description"] is None
    assert UUID(site.id).version == 4
    assert str(site.server) not in result.text
    assert client.get(BASE + "/status").json["data"]["state"] == "idle"
    assert submit(site, "delete", snapshot_id=site.id).status_code == 200
    assert not site.path.exists() and other.is_file()
    assert submit(site, "delete", snapshot_id=site.id).json["code"] == 1202
    other.unlink()
    assert client.get(BASE + "/list").json["data"] == {"count": 0, "snapshots": []}


def test_list_orders_mixed_snapshots_newest_first(site, monkeypatch):
    stamp = site.path.stat().st_mtime_ns + 10_000_000_000
    monkeypatch.setattr(service, "point_info", lambda path: (1, stamp))
    first = finish(site)["operation_id"]
    second = finish(site)["operation_id"]
    latest = site.folder / "another.zip"
    archive(latest)
    os.utime(latest, ns=(stamp + 10_000_000_000,) * 2)

    items = site.client.get(BASE + "/list").json["data"]["snapshots"]
    assert items[0]["filename"] == latest.name
    assert [item["id"] for item in items[1:]] == [second, first, site.id]


def test_snapshot_metadata_does_not_rename_file(site):
    response = site.client.post(
        BASE + "/metadata",
        json={
            "snapshot_id": site.id,
            "display_name": "  Boss 前存档  ",
            "description": "用于回滚最终战失败。",
            "tags": [" Boss ", "开荒", "Boss"],
        },
    )
    assert response.status_code == 200
    data = response.json["data"]
    assert schemas.SnapshotResponseSchema().validate(response.json) == {}
    assert data["source"] == "auto"
    assert data["tags"] == ["Boss", "开荒"]
    assert data["filename"] == NAME
    assert data["display_name"] == "Boss 前存档"
    assert data["description"] == "用于回滚最终战失败。"
    assert site.path.name == NAME

    listed = site.client.get(BASE + "/list").json["data"]["snapshots"][0]
    assert listed["display_name"] == "Boss 前存档"
    assert listed["description"] == "用于回滚最终战失败。"

    partial = site.client.post(
        BASE + "/metadata",
        json={"snapshot_id": site.id, "description": None},
    )
    assert partial.status_code == 200
    assert partial.json["data"]["display_name"] == "Boss 前存档"
    assert partial.json["data"]["description"] is None
    assert partial.json["data"]["tags"] == ["Boss", "开荒"]
    cleared = site.client.post(
        BASE + "/metadata", json={"snapshot_id": site.id, "tags": []}
    )
    assert cleared.json["data"]["tags"] == []
    assert cleared.json["data"]["display_name"] == "Boss 前存档"

    reset = site.client.post(
        BASE + "/metadata",
        json={"snapshot_id": site.id, "display_name": None},
    )
    assert reset.status_code == 200
    assert reset.json["data"]["display_name"] == NAME.removesuffix(".zip")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"snapshot_id": "not-a-uuid", "display_name": "x"},
        {"snapshot_id": None, "display_name": "x"},
        {"snapshot_id": "11111111-1111-4111-8111-111111111111"},
        {"display_name": "missing id"},
    ],
)
def test_snapshot_metadata_rejects_invalid_body(site, body):
    response = site.client.post(BASE + "/metadata", json=body)
    assert response.status_code == 422
    assert site.path.is_file()


@pytest.mark.parametrize("tags", ["a,b", [" "], [1], [None], None])
def test_invalid_tags_rejected_before_submit(site, tags):
    assert site.client.post(BASE + "/create", json={"tags": tags}).status_code == 422
    assert (
        site.client.post(
            BASE + "/metadata", json={"tags": tags, "snapshot_id": site.id}
        ).status_code
        == 422
    )


def test_old_metadata_tables_migrate(site):
    with model.database(site.workspace) as db:
        db.execute("ALTER TABLE snapshot DROP COLUMN tags")
        db.execute("DROP TABLE snapshot_task")
        db.execute(
            "CREATE TABLE snapshot_pending_name "
            "(server_dir TEXT, filename TEXT, display_name TEXT, "
            "PRIMARY KEY(server_dir, filename))"
        )
        db.execute("INSERT INTO snapshot_pending_name VALUES ('dir','x.zip','old')")
    model.init_database(site.workspace)
    model.init_database(site.workspace)
    assert site.service.sync_archives()[0]["tags"] == []
    with model.database(site.workspace) as db:
        row = db.execute(
            "SELECT display_name,description,tags FROM snapshot_task"
        ).fetchone()
        assert tuple(row) == ("old", None, "[]")


def test_snapshot_metadata_validation_and_methods(site):
    assert site.client.get(BASE + "/metadata").status_code == 405
    assert site.client.head(BASE + "/metadata").status_code == 405
    assert site.client.patch(BASE + "/metadata").status_code == 405
    assert (
        site.client.post(
            BASE + "/metadata",
            json={"snapshot_id": site.id, "display_name": "x" * 81},
        ).status_code
        == 422
    )
    assert (
        site.client.post(
            BASE + "/metadata",
            json={"snapshot_id": site.id, "description": "x" * 501},
        ).status_code
        == 422
    )
    assert (
        site.client.post(
            BASE + "/metadata",
            json={"snapshot_id": site.id, "display_name": "name", "unknown": True},
        ).status_code
        == 422
    )
    assert (
        site.client.post(
            BASE + "/metadata?snapshot_id=" + site.id,
            json={"snapshot_id": site.id, "display_name": "name"},
        ).status_code
        == 400
    )


def test_replaced_and_incomplete_archives(site):
    site.client.post(
        BASE + "/metadata",
        json={"snapshot_id": site.id, "display_name": "old metadata", "tags": ["old"]},
    )
    site.path.write_bytes(b"partial")
    assert submit(site).json["code"] == 1203
    assert submit(site, "delete", snapshot_id=site.id).json["code"] == 1203
    current = site.service.sync_archives()[0]
    assert current["status"] == "pending" and current["id"] != site.id
    assert submit(site, "delete", snapshot_id=current["id"]).json["code"] == 1203
    archive(site.path, b"replacement")
    refreshed = site.service.sync_archives()[0]
    assert refreshed["status"] == "ready" and refreshed["id"] != site.id
    assert (
        refreshed["display_name"] == NAME.removesuffix(".zip")
        and refreshed["description"] is None
        and refreshed["tags"] == []
    )
    assert submit(site, "delete", snapshot_id=site.id).json["code"] == 1202
    assert site.path.exists()


@pytest.mark.parametrize("action", ["restore", "delete"])
def test_reject_filename_duplicate_and_poisoned_database(site, action):
    url = BASE + "/delete" if action == "delete" else "/api/v1/snapshot/restore"
    assert site.client.get(url).status_code == 405
    assert site.client.head(url).status_code == 405
    param = "snapshot_id"
    assert site.client.post(url + f"?{param}=../bad").status_code == 422
    assert (
        site.client.post(url + f"?{param}=" + site.id + "&path=bad").status_code == 422
    )
    assert site.client.post(url, data=b"{}").status_code == 400
    assert (
        site.client.post(url, query_string={param: [site.id, site.id]}).status_code
        == 400
    )
    assert site.client.post(BASE + "/rollback?path=bad").status_code == 404
    assert site.client.get(BASE + "/list?path=bad").status_code == 400
    assert (
        site.client.get(BASE + "/status?operation_id=" + str(uuid4())).json["code"]
        == 1202
    )
    with model.database(site.workspace) as db:
        db.execute("UPDATE snapshot SET filename='../outside.zip'")
    target = site.server / "outside.zip"
    site.path.rename(target)
    assert submit(site, action, snapshot_id=site.id).json["code"] == 1203
    assert target.exists()
    check_world(site.server, b"old")


def test_no_hardlink_or_missing_directory(site):
    target = site.server / "outside.zip"
    target.hardlink_to(site.path)
    assert submit(site, "delete", snapshot_id=site.id).json["code"] == 1203
    assert site.service.list_snapshots()["count"] == 0
    site.folder.rename(site.server / "gone")
    assert site.client.get(BASE + "/list").json["code"] == 1204
    assert target.exists()


def test_restore_then_directory_restore_preserves_both_worlds(site):
    assert submit(site, "rollback").status_code == 404
    assert submit(site, snapshot_id=str(uuid4())).json["code"] == 1202
    result = finish(site)
    assert result["state"] == "succeeded" and result["step"] == 4
    op = result["operation_id"]
    assert op in directory_ids(site)
    check_world(site.server, b"new")
    assert not (site.server / "World/obsolete").exists()
    assert not (site.server / "config").exists()
    assert site.path.exists()
    assert submit(site, previous_restore_id=op).status_code == 422
    directories = site.server / ".gtnh-admin/directories"
    check_world(directories / op, b"old")
    assert not (site.workspace / "snapshot").exists()
    assert (site.workspace / "data.db").is_file()
    assert (
        create_app().test_client().get(BASE + "/status").json["data"]["operation_id"]
        == op
    )
    (site.server / "World/progress").touch()
    site.path.unlink()
    undone = finish(site, snapshot_id=op)
    assert undone["state"] == "succeeded" and undone["snapshot_id"] == op
    check_world(site.server, b"old")
    assert (site.server / "World/obsolete").is_file()
    check_world(directories / undone["operation_id"], b"new")
    assert (directories / undone["operation_id"] / "World/progress").is_file()
    assert finish(site, snapshot_id=op)["operation_id"] in directory_ids(site)
    assert finish(site, snapshot_id=undone["operation_id"])[
        "operation_id"
    ] in directory_ids(site)
    assert (site.server / "World/progress").is_file()


def test_online_restore_preserves_running_service(site, monkeypatch):
    other = create_app().test_client()
    driver = control.DockerGTNHControl
    container = SimpleNamespace(status="running")
    monkeypatch.setattr(
        driver, "_state", lambda self: control.ContainerState(container)
    )
    monkeypatch.setattr(driver, "validate", lambda self: self._state())
    monkeypatch.setattr(driver, "running_phase", lambda self, state: "started")
    monkeypatch.delattr(site.service.control, "maintenance_service_state")
    calls = []

    def stop():
        check_world(site.server, b"old")
        assert other.get("/api/v1/server/status").json["data"]["state"] == "restoring"
        for action in ("stop", "restart", "cleanup"):
            assert other.post("/api/v1/server/" + action).json["code"] == 1103
        calls.append("stop")
        container.status = "exited"
        return {"status": "succeeded"}

    def start():
        assert container.status == "exited"
        check_world(site.server, b"new")
        assert other.post("/api/v1/server/start").json["code"] == 1103
        assert other.post(BASE + "/create").json["code"] == 1103
        calls.append("start")
        container.status = "running"
        return {"status": "succeeded"}

    monkeypatch.setattr(site.service.control, "_run_stop", stop)
    monkeypatch.setattr(site.service.control, "_run_start", start)
    result = finish(site)
    assert result["state"] == "succeeded"
    assert result["restart_after"] is True
    assert calls == ["stop", "start"]
    check_world(site.service.root / "directories" / result["operation_id"], b"old")
    assert other.get("/api/v1/server/status").json["data"]["state"] == "started"
    check_world(site.server, b"new")


def test_online_directory_restore_preserves_running_service(site, monkeypatch):
    first = finish(site)["operation_id"]
    states = iter(["started", "stopped"])
    calls = []
    monkeypatch.setattr(
        site.service.control, "maintenance_service_state", lambda: next(states)
    )
    monkeypatch.setattr(
        site.service.control,
        "stop_for_maintenance",
        lambda: calls.append("stop"),
    )
    monkeypatch.setattr(
        site.service.control,
        "start_for_maintenance",
        lambda: calls.append("start"),
    )
    result = finish(site, snapshot_id=first)
    assert result["state"] == "succeeded"
    assert result["restart_after"] is True
    assert calls == ["stop", "start"]
    check_world(site.server, b"old")


@pytest.mark.parametrize("state", ["starting", "stopping", "restarting"])
def test_restore_rejects_transient_service_state(site, monkeypatch, state):
    monkeypatch.setattr(
        site.service.control, "maintenance_service_state", lambda: state
    )
    assert submit(site).json["code"] == 1203
    assert site.service.task is None
    check_world(site.server, b"old")


@pytest.mark.parametrize(
    "mode", ["ready", "late", "restart", "exit", "late_exit", "replay"]
)
def test_restore_lifecycle(site, monkeypatch, mode):
    from core.signal import Signal

    kernel = site.client.application.extensions["core"]
    driver = site.service.control
    states = iter(["started", "stopped"])
    monkeypatch.setattr(driver, "maintenance_service_state", lambda: next(states))
    monkeypatch.setattr(driver, "stop_for_maintenance", lambda: None)
    monkeypatch.setattr(driver, "_run_start", lambda: {"status": "succeeded"})
    attrs = {"StartedAt": "2026-12-29T09:50:03Z"}
    container = SimpleNamespace(id="abc", status="running", attrs={"State": attrs})
    monkeypatch.setattr(driver, "_state", lambda: control.ContainerState(container))
    assert site.service.startup_timeout == 600
    late = mode in ("late", "restart", "late_exit")
    site.service.startup_timeout = 0.02 if late else 5
    op = submit(site).json["data"]["operation_id"]
    with gevent.Timeout(3):
        while not site.service.pending_start():
            gevent.sleep(0.005)

    def status():
        return site.client.get(
            BASE + "/status", query_string={"operation_id": op}
        ).json["data"]["state"]

    if late:
        site.service.task.get(timeout=3)
        assert status() == "succeeded_start_timeout"
        model.init_database(site.workspace)
    if mode == "restart":
        attrs["StartedAt"] = "2026-12-29T09:52:15Z"
    timer = None
    if mode == "ready":
        timer = gevent.spawn(kernel._schedule)
        gevent.sleep(0.05)
        assert not site.service.task.ready()
    if timer is None:
        kernel.dispatch(Signal("server.observe"))
        assert not kernel.start_check.is_set()
    if mode in ("exit", "late_exit"):
        container.status = "exited"
    else:
        kernel.dispatch(
            Signal(
                "stdout",
                (
                    "2026-12-29T09:52:30Z#0000000001",
                    "[17:52:30] [Server thread/INFO]: Done (147.0s)! "
                    'For help, type "help" or "?"',
                    mode == "replay",
                ),
            )
        )
        if timer is None:
            assert kernel.start_check.is_set()
    if timer is not None:
        try:
            # 在下一次 5 秒兜底检查前，必须由就绪事件唤醒。
            site.service.task.get(timeout=2)
        finally:
            timer.kill()
    for _ in range(2):
        kernel.dispatch(Signal("server.observe"))
    site.service.task.get(timeout=2)
    assert status() == {
        "restart": "succeeded_start_timeout",
        "exit": "succeeded_start_failed",
        "late_exit": "succeeded_start_failed",
    }.get(mode, "succeeded")
    assert not site.service.pending_start()
    check_world(site.server, b"new")
    with model.database(site.workspace) as db:
        rows = db.execute(
            "SELECT payload FROM event WHERE resource_id=? ORDER BY id", (op,)
        ).fetchall()
    assert len(rows) == (2 if mode in ("late", "late_exit") else 1)
    assert bool(json.loads(rows[-1][0])["late_start"]) == (mode == "late")


def test_restore_startup_timeout_config(config_file, monkeypatch):
    monkeypatch.setenv("GTNH_SERVER_STARTUP_TIMEOUT", "321")
    assert load_config()["gtnh"]["server"]["startup_timeout"] == 321
    monkeypatch.setenv("GTNH_SERVER_STARTUP_TIMEOUT", "0")
    with pytest.raises(ConfigError):
        load_config()


def test_online_restore_start_failure_keeps_switched_world(site, monkeypatch):
    states = iter(["started", "stopped"])
    monkeypatch.setattr(
        site.service.control, "maintenance_service_state", lambda: next(states)
    )
    monkeypatch.setattr(site.service.control, "stop_for_maintenance", lambda: None)

    def fail_start():
        raise control.ControlConflict("start failed")

    monkeypatch.setattr(site.service.control, "start_for_maintenance", fail_start)
    result = finish(site)
    assert result["state"] == "succeeded_start_failed"
    assert result["restart_after"] is True
    assert result["operation_id"] in directory_ids(site)
    assert "服务启动失败" in result["error"]
    check_world(site.server, b"new")


def test_history_retention(site, monkeypatch):
    site.service.max_pre_restore = 2
    first, second = (finish(site)["operation_id"] for _ in range(2))
    with monkeypatch.context() as patch:
        patch.setattr(files.shutil, "disk_usage", lambda p: SimpleNamespace(free=0))
        failed = finish(site)
    assert failed["state"] == "failed" and failed["operation_id"] not in directory_ids(
        site
    )
    assert submit(site, snapshot_id=failed["operation_id"]).json["code"] == 1202
    third = finish(site, snapshot_id=first)
    check_world(site.server, b"old")
    assert directory_ids(site) == {third["operation_id"], second}
    assert submit(site, snapshot_id=first).json["code"] == 1203
    assert not (site.service.root / "directories" / first).exists()
    assert site.path.exists()


def test_retention_configuration(config_file, monkeypatch):
    settings = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    snapshot = settings["gtnh"]["snapshot"]
    del snapshot["max_pre_restore"]
    config_file.write_text(yaml.safe_dump(settings), encoding="utf-8")
    assert load_config()["gtnh"]["snapshot"]["max_pre_restore"] == 5
    snapshot["max_pre_restore"] = 2
    config_file.write_text(yaml.safe_dump(settings), encoding="utf-8")
    assert load_config()["gtnh"]["snapshot"]["max_pre_restore"] == 2
    for value in ("0", "-1", "x", "1.5"):
        monkeypatch.setenv("GTNH_SNAPSHOT_MAX_PRE_RESTORE", value)
        with pytest.raises(ConfigError):
            load_config()
    monkeypatch.setenv("GTNH_ENABLED", "false")
    assert load_config()["gtnh"] == {"enabled": False}


def test_table_migration_preserves_metadata_and_usable_history(site):
    site.service.update_metadata(
        site.id, {"display_name": "升级前", "description": "保留"}
    )
    op = finish(site)["operation_id"]
    with model.database(site.workspace) as db:
        db.execute("ALTER TABLE snapshot RENAME TO backups")
        db.execute("ALTER TABLE snapshot_restore RENAME TO restore_operations")
    model.init_database(site.workspace)
    model.init_database(site.workspace)
    item = site.service.sync_archives()[0]
    assert (item["id"], item["display_name"], item["description"]) == (
        site.id,
        "升级前",
        "保留",
    )
    assert op in directory_ids(site)
    assert finish(site, snapshot_id=op)["state"] == "succeeded"
    check_world(site.server, b"old")


def test_table_migration_conflict_rolls_back(site):
    with model.database(site.workspace) as db:
        db.execute("ALTER TABLE snapshot RENAME TO backups")
        db.execute("CREATE TABLE restore_operations (id TEXT)")
    with pytest.raises(sqlite3.DatabaseError, match="同时存在"):
        model.init_database(site.workspace)
    with model.database(site.workspace) as db:
        assert db.execute("SELECT id FROM backups").fetchone()[0] == site.id
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='snapshot'"
        ).fetchone()


def test_legacy_history_and_smaller_limit_on_restart(site, monkeypatch):
    first, second = (finish(site)["operation_id"] for _ in range(2))
    with model.database(site.workspace) as db:
        for column in ("created_at", "snapshot_key", "expired"):
            db.execute(f"ALTER TABLE snapshot_restore DROP COLUMN {column}")
    monkeypatch.setenv("GTNH_SNAPSHOT_MAX_PRE_RESTORE", "1")
    restarted = create_app().extensions["core"].snapshot
    assert {
        i["id"]
        for i in restarted.list_snapshots()["snapshots"]
        if i["kind"] == "directory"
    } == {second}
    assert restarted.status(second)["created_at"] is None
    assert not (site.service.root / "directories" / first).exists()
    monkeypatch.setattr(
        restarted.control, "maintenance_service_state", lambda: "stopped"
    )
    new = restarted.restore(second)["operation_id"]
    restarted.task.get(timeout=5)
    assert restarted.status(new)["state"] == "succeeded"


def test_failed_cleanup_preserves_replacement_and_completed_switch(site):
    site.service.max_pre_restore = 1
    first = finish(site)["operation_id"]
    directory = site.service.root / "directories" / first
    directory.rename(directory.with_name("offline-copy"))
    directory.mkdir()
    marker = directory / "unrelated"
    marker.touch()
    assert first not in directory_ids(site)
    assert finish(site)["state"] == "succeeded"
    assert marker.exists()
    assert submit(site, snapshot_id=first).json["code"] == 1203


def test_history_scoped_to_server(site, monkeypatch):
    op = finish(site)["operation_id"]
    monkeypatch.setenv("GTNH_SNAPSHOT_SERVER_DIR", str(site.folder))
    other = create_app().test_client()
    assert other.get(BASE + "/history").status_code == 404
    assert other.get(BASE + "/status?operation_id=" + op).json["code"] == 1202
    assert other.post("/api/v1/snapshot/restore?snapshot_id=" + op).json["code"] == 1202


def test_partial_copy_leaves_live_world_and_source_intact(site, monkeypatch):
    site.service.max_pre_restore = 1
    op = finish(site)["operation_id"]
    source = site.service.root / "directories" / op

    def partial_copy(src, dst):
        dst.mkdir()
        (dst / "partial").touch()
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(service.shutil, "copytree", partial_copy)
    failed = finish(site, snapshot_id=op)
    assert failed["state"] == "failed" and failed["operation_id"] not in directory_ids(
        site
    )
    assert op in directory_ids(site)
    check_world(source, b"old")
    check_world(site.server, b"new")
    assert not list((site.service.root / "staging").iterdir())


@pytest.mark.parametrize("state", ["starting", "stopping", "restarting", "unavailable"])
def test_require_terminal_service_state(site, monkeypatch, state):
    monkeypatch.setattr(
        site.service.control, "maintenance_service_state", lambda: state
    )
    assert submit(site).json["code"] == 1203
    check_world(site.server, b"old")


def test_controller_unavailable_and_pending_start(site, monkeypatch):
    def unavailable():
        raise control.EngineUnavailable()

    with monkeypatch.context() as patch:
        patch.setattr(site.service.control, "maintenance_service_state", unavailable)
        assert submit(site).json["code"] == 1101
    (site.workspace / "start-test.pending").touch()
    assert submit(site).json["code"] == 1203
    check_world(site.server, b"old")


def test_service_restarted_during_extraction(site, monkeypatch):
    states = iter(["stopped", "started"])
    monkeypatch.setattr(
        site.service.control, "maintenance_service_state", lambda: next(states)
    )
    assert finish(site)["state"] == "failed"
    check_world(site.server, b"old")


@pytest.mark.parametrize("failure", [1, 2, 3, 4])
@pytest.mark.parametrize("action", ["zip", "directory"])
def test_rename_failure_reverses_all_moves(site, monkeypatch, failure, action):
    query = {}
    if action == "directory":
        query["snapshot_id"] = finish(site)["operation_id"]
    original = service._move
    count = 0

    def move(src, dst):
        nonlocal count
        count += 1
        if count == failure:
            raise OSError(errno.EXDEV, "private")
        original(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(service, "_move", move)
        result = finish(site, **query)
    assert result["state"] == "failed" and "private" not in result["error"]
    check_world(site.server, b"new" if action == "directory" else b"old")
    assert finish(site, **query)["state"] == "succeeded"


def test_failed_compensation_blocks_launch_and_further_writes(site, monkeypatch):
    original = service._move

    def move(src, dst):
        if src == site.server / "World":
            return original(src, dst)
        raise PermissionError()

    monkeypatch.setattr(service, "_move", move)
    result = finish(site)
    assert result["state"] == "recovery_required"
    assert result["step"] == 1
    assert submit(site).json["code"] == 1203
    monkeypatch.setattr(
        control.DockerGTNHControl,
        "validate",
        lambda self: control.ContainerState(SimpleNamespace(status="exited")),
    )
    client = create_app().test_client()
    for action in ("start", "restart"):
        assert client.post("/api/v1/server/" + action).json["code"] == 1103
    assert (
        site.service.root / "directories" / result["operation_id"] / "World/level.dat"
    ).read_bytes() == b"old"


@pytest.mark.parametrize(
    "bad",
    [
        "../escape",
        "World/../../escape",
        "/abs",
        "C:/bad",
        "World\\bad",
        "link",
        "missing",
    ],
)
def test_bad_archive_cannot_be_restored(site, bad):
    if bad == "link":
        bad = zipfile.ZipInfo("World/link")
        bad.external_attr = (stat.S_IFLNK | 0o777) << 16
    archive(site.path, extra=bad, prospecting=bad != "missing")
    if bad == "World\\bad":
        # Windows 的 zipfile 写入时会自动把反斜杠规范成正斜杠。
        site.path.write_bytes(
            site.path.read_bytes().replace(b"World/bad", b"World\\bad")
        )
    os.utime(site.path, (time.time() - 60,) * 2)
    item = site.service.sync_archives()[0]
    assert item["status"] == "invalid"
    assert submit(site, snapshot_id=item["id"]).json["code"] == 1203
    check_world(site.server, b"old")


def test_crc_failure_and_disk_full(site, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(files.shutil, "disk_usage", lambda p: SimpleNamespace(free=0))
        assert finish(site)["state"] == "failed"
    site.path.write_bytes(site.path.read_bytes().replace(b"new", b"bad", 1))
    site.id = site.service.sync_archives()[0]["id"]
    assert finish(site)["state"] == "failed"
    check_world(site.server, b"old")
    assert not list((site.service.root / "staging").iterdir())


def test_active_restore_excludes_start_and_delete_across_apps(site, monkeypatch):
    monkeypatch.setattr(
        control.DockerGTNHControl, "_state", lambda self: control.ContainerState()
    )
    monkeypatch.setattr(
        control.DockerGTNHControl,
        "validate",
        lambda self: control.ContainerState(SimpleNamespace(status="exited")),
    )
    assert submit(site).status_code == 202
    other = create_app().test_client()
    assert other.get(BASE + "/status").json["data"]["state"] == "preparing"
    for action in ("start", "restart"):
        assert other.post("/api/v1/server/" + action).json["code"] == 1103
    stopped = other.post("/api/v1/server/stop")
    assert stopped.status_code == 200
    assert stopped.json["data"]["state"] == "stopped"
    assert submit(site, "delete", snapshot_id=site.id).json["code"] == 1203
    assert submit(site).json["code"] == 1103
    assert other.get(BASE + "/list").status_code == 200
    site.service.task.get(timeout=5)
    assert site.service.status()["state"] == "succeeded"


def test_active_restore_coordinates_all_snapshot_interfaces(site, monkeypatch):
    first = finish(site)["operation_id"]
    entered, release = gevent.event.Event(), gevent.event.Event()
    original = service.extract
    original_io = service._file_io

    def blocked(func, *args):
        if func is original:
            entered.set()
            assert release.wait(timeout=5)
        return original_io(func, *args)

    monkeypatch.setattr(service, "_file_io", blocked)
    assert submit(site).status_code == 202
    assert entered.wait(timeout=2)

    other = create_app().test_client()
    snapshot_create = other.post("/api/v1/snapshot/create")
    assert snapshot_create.status_code == 200 and snapshot_create.json["code"] == 1103
    assert snapshot_create.json["message"] == "服务生命周期正在维护，请稍后再试"
    assert (
        other.post(
            "/api/v1/snapshot/restore", query_string={"snapshot_id": first}
        ).json["code"]
        == 1203
    )
    assert (
        other.post(BASE + "/delete", query_string={"snapshot_id": site.id}).json["code"]
        == 1203
    )

    metadata = other.post(
        BASE + "/metadata",
        json={"snapshot_id": site.id, "description": "active restore"},
    )
    assert metadata.status_code == 200 and metadata.json["code"] == 1203
    for action in ("add", "remove"):
        result = other.post(f"/api/v1/rcon/whitelist/{action}?player_name=Steve")
        assert result.status_code == 200 and result.json["code"] == 1103
    assert other.get(BASE + "/list").status_code == 200
    assert other.get(BASE + "/history").status_code == 404
    assert other.get(BASE + "/status").status_code == 200

    release.set()
    site.service.task.get(timeout=5)
    assert site.service.status()["state"] == "succeeded"


def test_worker_exit_during_switch_blocks_start(site, monkeypatch):
    code = """
from gevent import monkey
monkey.patch_all()
import os, sys
from pathlib import Path
from service import snapshot_service as service
class Stopped:
    def maintenance_service_state(self):
        return "stopped"
snapshot = service.GTNHSnapshotService(Stopped(), sys.argv[1], Path(sys.argv[2]), 5)
original = service._move
def crash(src, dst):
    original(src, dst)
    os._exit(23)
service._move = crash
snapshot.restore(sys.argv[3])
snapshot.task.get(timeout=5)
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(site.server), str(site.workspace), site.id],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
        timeout=15,
        capture_output=True,
    )
    assert result.returncode == 23, result.stderr
    monkeypatch.setattr(
        control.DockerGTNHControl,
        "validate",
        lambda self: control.ContainerState(SimpleNamespace(status="exited")),
    )
    other = create_app().test_client()
    assert other.get(BASE + "/status").json["data"]["state"] == "recovery_required"
    assert other.post("/api/v1/server/start").json["code"] == 1103
    assert not (site.server / "World").exists()
    assert len(list((site.service.root / "directories").glob("*/World/level.dat"))) == 1


def test_real_rename_cross_mount_error_and_read_only_delete(site, monkeypatch):
    def denied(*args):
        raise PermissionError("private storage error")

    def cross_mount(*args):
        raise OSError(errno.EXDEV, "private mount name")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", denied)
        response = submit(site, "delete", snapshot_id=site.id)
        assert (
            response.status_code == 200
            and response.json["code"] == 1204
            and "private" not in response.text
        )
    assert site.path.is_file()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", cross_mount)
        result = finish(site)
    assert result["state"] == "failed" and "同一挂载" in result["error"]
    check_world(site.server, b"old")


def test_threadpool_is_used_for_zip_io(site, monkeypatch):
    from threading import get_native_id

    main = get_native_id()
    calls = []
    original = service.extract

    def checked(*args):
        calls.append(get_native_id())
        original(*args)

    monkeypatch.setattr(service, "extract", checked)
    assert finish(site)["state"] == "succeeded"
    assert len(calls) == 1 and calls[0] != main
    assert not list((site.service.root / "staging").iterdir())


def test_pre_switch_interruption_does_not_block_server(site):
    op = str(uuid4())
    with model.database(site.workspace) as db:
        db.execute(
            """INSERT INTO snapshot_restore (id, server_dir, snapshot_id, state)
               VALUES (?, ?, ?, 'extracting')""",
            (op, str(site.server), site.id),
        )
    assert site.service.status(op)["state"] == "failed"
    assert not model.unsafe_restore(site.workspace)
    check_world(site.server, b"old")
    assert finish(site)["state"] == "succeeded"


def test_interrupted_post_switch_start_is_reported_without_recovery_requirement(
    site,
):
    op = str(uuid4())
    with model.database(site.workspace) as db:
        db.execute(
            """INSERT INTO snapshot_restore
               (id, server_dir, snapshot_id, state, restart_after)
               VALUES (?, ?, ?, 'starting_service', 1)""",
            (op, str(site.server), site.id),
        )
    model.mark_interrupted(site.workspace)
    with model.database(site.workspace) as db:
        row = db.execute(
            "SELECT state, error, restart_after FROM snapshot_restore WHERE id=?",
            (op,),
        ).fetchone()
    assert row["state"] == "succeeded_start_failed"
    assert row["restart_after"] == 1
    assert "服务启动中断" in row["error"]
    assert not model.unsafe_restore(site.workspace)


def test_restore_resolves_display_name_and_id(site):
    site.service.update_metadata(site.id, {"display_name": "第一 周目"})
    result = finish(site, target=" 第一 周目 ")
    assert result["snapshot_id"] == site.id
    check_world(site.server, b"new")
    point = result["operation_id"]
    assert finish(site, target="checkpoint-" + site.id[:8])["snapshot_id"] == point
    check_world(site.server, b"old")
    assert finish(site, target=site.id[:8])["snapshot_id"] == site.id
    assert finish(site, target=site.id)["snapshot_id"] == site.id


def test_uuid_shaped_name_only_matches_existing_id_first(site):
    label = str(uuid4())
    site.service.update_metadata(site.id, {"display_name": label})
    assert finish(site, target=label)["snapshot_id"] == site.id
    op = finish(site, snapshot_id=site.id)["operation_id"]
    site.service.update_metadata(site.id, {"display_name": op})
    assert finish(site, target=op)["snapshot_id"] == op


def test_restore_rejects_ambiguous_targets_before_switch(site):
    archive(site.folder / "other.zip")
    items = site.service.list_snapshots()["snapshots"]
    other = next(item["id"] for item in items if item["id"] != site.id)
    with model.database(site.workspace) as db:
        db.execute("UPDATE snapshot SET display_name='旧同名'")
    result = submit(site, target="旧同名")
    assert result.json["code"] == 1203 and "同名" in result.json["message"]
    assert submit(site, target="不存在").json["code"] == 1202
    assert submit(site, target="  ").status_code == 422
    assert submit(site, target="旧同名", snapshot_id=site.id).status_code == 422
    site.service.update_metadata(other, {"display_name": site.id[:8]})
    assert submit(site, target=site.id[:8]).json["code"] == 1203
    assert site.service.task is None
    check_world(site.server, b"old")
    assert finish(site, snapshot_id=site.id)["snapshot_id"] == site.id


def test_reserved_names_and_rename_conflicts(site, monkeypatch):
    from service import rcon_service

    sent = []

    def send(cfg, name):
        sent.append(name)
        return {"accepted": True}

    monkeypatch.setattr(site.service.control, "status", lambda: {"ready": True})
    monkeypatch.setattr(rcon_service, "create_snapshot", send)
    site.service.monitor.limit = 3

    def create(name):
        return site.client.post(BASE + "/create", json={"display_name": name})

    def rename(name):
        return site.client.post(
            BASE + "/metadata", json={"snapshot_id": site.id, "display_name": name}
        )

    archive(site.folder / "existing.zip")
    assert create("existing").json["code"] == 1203
    assert rename("existing").json["code"] == 1203
    assert rename("名称").json["code"] == 0
    assert rename("名称").json["code"] == 0
    assert create(" 名称 ").json["code"] == 1203
    assert create("预留").status_code == 202
    assert create("预留").json["code"] == 1203
    assert rename("预留").json["code"] == 1203
    assert len(sent) == 1
    assert create(site.path.stem).status_code == 202
    assert rename(None).json["code"] == 1203


def test_checkpoint_name_tracks_target_and_preserves_renames(site):
    first = finish(site)["operation_id"]
    second = finish(site)["operation_id"]
    name = f"checkpoint-{site.id[:8]}"

    def points():
        return {
            item["id"]: item
            for item in site.service.list_snapshots()["snapshots"]
            if item["source"] == "checkpoint"
        }

    items = points()
    assert items[first]["display_name"] == name
    assert items[second]["display_name"] == name + "-2"
    assert items[first]["filename"] != items[second]["filename"]
    site.service.update_metadata(first, {"display_name": "保留名称"})
    site.service._prepare_directories()
    assert points()[first]["display_name"] == "保留名称"
    assert (
        site.service.update_metadata(first, {"display_name": None})["display_name"]
        == name
    )
    third = finish(site, snapshot_id=first)["operation_id"]
    assert points()[third]["display_name"] == f"checkpoint-{first[:8]}"


def test_snapshot_cycle(site):
    assert site.client.post(BASE + "/rollback").status_code == 404
    op = finish(site)["operation_id"]
    url = "/api/v1/snapshot/list"
    items = site.client.get(url).json["data"]["snapshots"]
    assert {i["kind"] for i in items} == {"directory", "zip"}
    directory = next(i for i in items if i["kind"] == "directory")
    assert directory["display_name"] == f"checkpoint-{site.id[:8]}"
    assert directory["source"] == "checkpoint"
    site.service.update_metadata(op, {"tags": ["checkpoint"]})
    assert (
        site.client.post(
            BASE + "/metadata", json={"snapshot_id": op, "display_name": "原进度"}
        ).status_code
        == 200
    )
    assert finish(site, snapshot_id=op)["state"] == "succeeded"
    check_world(site.server, b"old")
    assert site.client.get(url).json["data"]["count"] == 3
    assert submit(site, "delete", snapshot_id=op).status_code == 200
    assert site.client.get(url).json["data"]["count"] == 2
    assert submit(site, snapshot_id=op).status_code != 202


def test_overlapping_snapshot_submissions(site, monkeypatch):
    from service import rcon_service

    other = create_app().test_client()
    entered, release = gevent.event.Event(), gevent.event.Event()

    def status():
        entered.set()
        assert release.wait(timeout=5)
        return {"ready": True}

    monkeypatch.setattr(site.service.control, "status", status)
    monkeypatch.setattr(
        rcon_service, "create_snapshot", lambda cfg, name: {"accepted": True}
    )
    first = gevent.spawn(site.client.post, BASE + "/create")
    try:
        assert entered.wait(timeout=2)
        duplicate = other.post(BASE + "/create")
        assert duplicate.status_code == 200 and duplicate.json["code"] == 1103
        assert duplicate.json["message"] == "当前正在创建其他快照"
    finally:
        release.set()
        result = first.get(timeout=5)
    assert result.status_code == 202
    assert result.json["message"] == "开始创建快照"


def test_named_creates_reconcile_without_logs_after_restart(site, monkeypatch):
    from service import rcon_service

    names = []

    def send(cfg, name):
        assert UUID(hex=name).version == 4 and len(name) == 32
        names.append(name + ".zip")
        return {"accepted": True}

    monkeypatch.setattr(site.service.control, "status", lambda: {"ready": True})
    monkeypatch.setattr(rcon_service, "create_snapshot", send)
    site.service.monitor.limit = 4
    labels = ["第一次 登月", "第二次 登月", "../World.zip", None]
    for i, label in enumerate(labels):
        body = {"display_name": label} if label else {}
        body.update(description=f"步骤 {i}", tags=["同名", str(i)])
        result = site.client.post(BASE + "/create", json=body)
        assert result.status_code == 202 and result.json["data"]["accepted"]
    assert len(set(names)) == 4
    client = create_app().test_client()
    service = client.application.extensions["core"].snapshot

    def listing():
        rows = client.get(BASE + "/list").json["data"]["snapshots"]
        return {row["filename"]: row for row in rows}

    for name in names[1:]:
        archive(site.folder / name)
    archive(site.folder / "automatic.zip")
    items = listing()
    assert items["automatic.zip"]["display_name"] == "automatic"
    assert items[names[0]]["status"] == "creating"
    assert all(items[n]["status"] == "ready" for n in names[1:])
    first = site.folder / names[0]
    first.write_bytes(b"partial")
    prefix = "[02:45:52] [Thread-14/INFO] [Server Utilities]: "
    lines = [
        (str(i), prefix + "Suspended world saving in 3 dimensions for backup")
        for i in range(1, 5)
    ]
    lines.extend(
        (str(i), prefix + f"Created /gtnh/./backups/{name} from /gtnh/./World")
        for i, name in enumerate(reversed(names), 5)
    )
    monkeypatch.setattr(service.control, "iter_stdout", lambda since: iter(lines))
    with service.monitor.synchronized() as progress:
        assert list(progress.files) == [first.name]
    assert listing()[first.name]["status"] == "creating"
    archive(first)
    service.monitor.reconcile()
    items = listing()
    for i, (name, label) in enumerate(zip(names, labels, strict=True)):
        assert items[name]["source"] == "manual"
        assert items[name]["tags"] == ["同名", str(i)]
        assert items[name]["description"] == f"步骤 {i}"
        assert items[name]["display_name"] == (label or name.removesuffix(".zip"))
    assert len({items[n]["id"] for n in names}) == 4
    with model.database(site.workspace) as db:
        assert not db.execute("SELECT * FROM snapshot_task").fetchall()
    archive(first, world=b"replacement")
    assert listing()[first.name]["display_name"] == first.stem


def test_pending_name_survives_only_uncertain_writes(site, monkeypatch):
    from service import rcon_service

    monkeypatch.setattr(site.service.control, "status", lambda: {"ready": True})

    def send(cfg, name):
        if reply == "busy":
            return {"accepted": False}
        if reply == "reject":
            raise rcon_service.RconCommandRejectedError("拒绝")
        raise rcon_service.RconWriteUncertainError("未知")

    monkeypatch.setattr(rcon_service, "create_snapshot", send)
    for reply, code in (("busy", 1103), ("reject", 1006), ("unknown", 1007)):
        result = site.client.post(BASE + "/create", json={"display_name": reply})
        assert result.status_code == 200 and result.json["code"] == code
        with model.database(site.workspace) as db:
            rows = db.execute("SELECT display_name FROM snapshot_task")
            assert [r[0] for r in rows] == (["unknown"] if reply == "unknown" else [])


def test_snapshot_stream(site, monkeypatch):
    from core.snapshot_events import SnapshotHandler
    from core.stdout import StdoutListener
    from service import rcon_service

    monitor = site.service.monitor
    other = SnapshotHandler(
        site.service,
        1,
        StdoutListener(
            site.service.control, site.client.application.extensions["core"].dispatch
        ),
    )
    lines = []
    monkeypatch.setattr(site.service.control, "iter_stdout", lambda since: iter(lines))
    monkeypatch.setattr(site.service.control, "status", lambda: {"ready": True})
    monkeypatch.setattr(
        rcon_service, "create_snapshot", lambda cfg, name: {"accepted": True}
    )
    url = "/api/v1/snapshot/create"
    first = site.client.post(url)
    assert first.status_code == 202
    task_id = first.json["data"]["id"]
    busy = site.client.post(url)
    assert busy.status_code == 200 and busy.json["code"] == 1103
    assert busy.json["message"] == "当前正在创建其他快照"
    start = (
        "[06:55:26] [Server thread/INFO] [Server Utilities]: "
        "Suspended world saving in 54 dimensions for backup"
    )
    created = (
        "[06:55:27] [ServerUtilities backup/INFO] [Server Utilities]: "
        "Created /gtnh/./backups/{} from /gtnh/./World"
    )
    lines.extend(
        [
            ("1", "<player> " + start),
            ("2", start),
            ("3", start),
            ("4", created.format(NAME)),
        ]
    )
    for worker in [other, monitor]:
        with worker.synchronized() as progress:
            assert len(progress.starts) == 1 and progress.active
    assert submit(site).json["code"] == 1103
    with pytest.raises(control.ControlConflict):
        site.service.control._check_snapshot()
    name = UUID(task_id).hex + ".zip"
    lines.append(("5", created.format(name)))
    with pytest.raises(control.ControlConflict):
        other.guard()
    archive(site.folder / name)
    monitor.guard()
    with model.database(site.workspace) as db:
        assert (
            db.execute(
                "SELECT status FROM snapshot WHERE filename=?", (name,)
            ).fetchone()[0]
            == "ready"
        )
    assert site.client.post(url).status_code == 202
    other.limit = 2
    assert other.submit(lambda name: {"accepted": False}) == {"accepted": False}
    assert other.submit(lambda name: {"accepted": True})["accepted"]
    with pytest.raises(control.ControlConflict):
        other.submit(lambda name: pytest.fail())


def test_invalid_limit(monkeypatch, config_file):
    monkeypatch.setenv("GTNH_SNAPSHOT_MAX_CONCURRENT", "0")
    with pytest.raises(ConfigError):
        load_config()


def test_stdout_cursor_and_chunks(monkeypatch):
    from contextlib import nullcontext

    driver = object.__new__(control.DockerGTNHControl)
    driver.engine_timeout = 1
    calls = []

    def logs(**kwargs):
        calls.append(kwargs["since"])
        return [b"2026-12-18T06:55:26.550389385Z he", b"llo\n"]

    monkeypatch.setattr(driver, "_client", lambda **kw: nullcontext())
    monkeypatch.setattr(driver, "_container", lambda client: SimpleNamespace(logs=logs))
    [(stamp, line)] = driver.iter_stdout("")
    assert line == "hello"
    assert list(driver.iter_stdout(stamp)) == [(stamp, line)]
    assert calls[0] is None and calls[1] > 0


def test_snapshot_contract(site):
    paths = site.client.get("/api/v1/openapi.json").json["paths"]
    assert {p for p in paths if p.startswith(BASE + "/")} == {
        BASE + "/" + op
        for op in ("create", "list", "metadata", "delete", "restore", "status")
    }
    for path in (
        "backup/list",
        "backup/status",
        "backup/history",
        "backup/restore",
        "backup/rollback",
        "backup/delete",
        "backup/metadata",
        "rcon/backup/start",
        "restore",
        "snapshot/history",
        "snapshot/rollback",
    ):
        url = "/api/v1/" + path
        assert url not in paths
        assert site.client.get(url).status_code == 404
        assert site.client.post(url).status_code == 404
    for op in ("restore", "delete"):
        assert (
            site.client.post(
                BASE + "/" + op, query_string={"backup_id": site.id}
            ).status_code
            == 422
        )
    status = finish(site)
    assert status["snapshot_id"] == site.id
    assert (
        not {"action", "source_operation_id", "can_rollback", "backup_id"}
        & status.keys()
    )


def test_snapshot_migration_preserves_directories_and_cursor(site):
    op = finish(site)["operation_id"]
    root = site.service.root
    (root / "directories").rename(root / "rollback")
    root.rename(site.workspace / "backup")
    with model.database(site.workspace) as db:
        db.execute(
            "ALTER TABLE snapshot_restore RENAME COLUMN snapshot_id TO backup_id"
        )
        db.execute("ALTER TABLE snapshot_restore RENAME TO backup_history")
        db.execute("ALTER TABLE snapshot_stream RENAME COLUMN starts TO running")
        db.execute("ALTER TABLE snapshot_stream RENAME TO backup_stream")
        db.execute(
            "INSERT INTO backup_stream VALUES (?, '2026-12-18T07:30:00Z', 1, '[]')",
            (str(site.server),),
        )
    restarted = create_app().extensions["core"].snapshot
    assert restarted.status(op)["snapshot_id"] == site.id
    assert op in directory_ids(site)
    with model.database(site.workspace) as db:
        row = db.execute("SELECT cursor,starts FROM snapshot_stream").fetchone()
        assert row[0] == "2026-12-18T07:30:00Z"
        assert len(json.loads(row[1])) == 1
    assert submit(site, snapshot_id=op).json["code"] == 1103
    check_world(site.workspace / "snapshot/directories" / op, b"old")


def test_conflicting_storage_does_not_replace_directories(site):
    op = finish(site)["operation_id"]
    (site.workspace / "backup").mkdir()
    with pytest.raises(files.SnapshotStorageError, match="同时存在"):
        create_app()
    check_world(site.service.root / "directories" / op, b"old")


def test_legacy_snapshot_config(config_file, monkeypatch):
    cfg = yaml.safe_load(config_file.read_text(encoding="utf8"))
    old = cfg["gtnh"]["backup"] = cfg["gtnh"].pop("snapshot")
    old["max_rollback_points"] = old.pop("max_pre_restore")
    config_file.write_text(yaml.safe_dump(cfg), encoding="utf8")
    monkeypatch.setenv("GTNH_BACKUP_MAX_ROLLBACK_POINTS", "7")
    monkeypatch.setenv("GTNH_BACKUP_MAX_CONCURRENT", "3")
    monkeypatch.setenv("GTNH_BACKUP_SERVER_DIR", str(config_file.parent))
    assert load_config()["gtnh"]["snapshot"] == dict(
        server_dir=str(config_file.parent),
        max_pre_restore=7,
        max_concurrent=3,
        create_timeout=600,
    )
    monkeypatch.setenv("GTNH_SNAPSHOT_MAX_PRE_RESTORE", "9")
    assert load_config()["gtnh"]["snapshot"]["max_pre_restore"] == 9
    cfg["gtnh"]["snapshot"] = {}
    config_file.write_text(yaml.safe_dump(cfg), encoding="utf8")
    with pytest.raises(ConfigError, match="同时配置"):
        load_config()


@pytest.mark.parametrize("mode", ["restart", "replace", "cleanup", "idle"])
def test_stdout_rotates_blocked_stream_and_replays_done(site, monkeypatch, mode):
    from gevent.event import Event
    from gevent.socket import socketpair

    from core import stdout
    from core.signal import Signal

    kernel = site.client.application.extensions["core"]
    attrs = {"StartedAt": "2099-01-01T00:00:00Z"}
    container = SimpleNamespace(id="a", status="running", attrs={"State": attrs})
    current = container
    monkeypatch.setattr(
        kernel.control, "_state", lambda: control.ContainerState(current)
    )
    old, writer = socketpair()
    opened = Event()
    closed = Event()
    switched = Event()
    paused = Event()
    streams = []
    logs = [
        (
            "2099-01-01T00:00:01Z",
            "[00:00:01] [Server thread/INFO]: Starting minecraft server version 1.7.10",
        )
    ]

    def read(since, *, follow=False):
        if not follow:
            yield from logs
            if current is None:
                paused.set()
            return
        streams.append(since)
        if len(streams) == 1:
            try:
                opened.set()
                old.recv(1)  # 模拟停服后旧 socket 仍然阻塞
            finally:
                old.close()
                closed.set()
        else:
            assert closed.is_set()
            yield from logs
            switched.set()
            Event().wait()

    monkeypatch.setattr(kernel.control, "iter_stdout", read)
    if mode == "idle":
        monkeypatch.setattr(stdout, "_IDLE_SECONDS", 0.2)
    observe = Signal("server.observe")
    kernel.dispatch(observe)
    owner = gevent.spawn(kernel.listener.watch)
    try:
        assert opened.wait(timeout=3)
        kernel.dispatch(observe)
        gevent.sleep(0.01)
        assert not closed.is_set()
        if mode == "cleanup":
            current = None
            kernel.dispatch(observe)
            assert paused.wait(timeout=3) and closed.is_set()
            assert len(streams) == 1
            current = container
        if mode in ("cleanup", "replace"):
            container.id = "b"
        if mode in ("cleanup", "restart"):
            attrs["StartedAt"] = "2099-01-01T00:00:02Z"
        op = kernel.lifecycle.track("server.start", None)
        logs.append(
            (
                "2099-01-01T00:00:03Z",
                "[00:00:03] [Server thread/INFO]: Done (4.059s)! "
                'For help, type "help" or "?"',
            )
        )
        kernel.dispatch(observe)
        assert switched.wait(timeout=3)
        assert streams == [logs[0][0], logs[-1][0]]
        assert kernel.control.status()["ready"]
        with model.database(site.workspace) as db:
            rows = db.execute("SELECT type,payload FROM event ORDER BY id").fetchall()
        assert [r["type"] for r in rows] == [
            "gtnh.server.starting",
            "gtnh.server.started",
        ]
        assert json.loads(rows[-1]["payload"])["operation_ids"] == [op]
    finally:
        owner.kill()
        writer.close()
        old.close()


def test_follow_takeover_replay_and_delayed_archive(site, monkeypatch):
    from gevent.event import Event

    from core.snapshot_events import SnapshotHandler
    from core.stdout import StdoutListener

    first = site.service.monitor.listener
    second = StdoutListener(
        site.service.control, site.client.application.extensions["core"].dispatch
    )
    SnapshotHandler(site.service, 1, second)
    ready = Event()
    hold = Event()
    closed = []
    calls = []
    start = "[06:55:26] [Server thread/INFO] [Server Utilities]: " + (
        "Suspended world saving in 54 dimensions for backup"
    )
    filename = "2026-12-18-08-11-01.zip"
    created = (
        "[06:55:27] [ServerUtilities backup/INFO] [Server Utilities]: "
        f"Created /gtnh/./backups/{filename} from /gtnh/./World"
    )
    lines = []

    def stdout(since, *, follow=False):
        calls.append(follow)
        if not follow:
            yield from lines
            return
        try:
            if not lines:
                lines.extend([("1", start), ("1", start), ("2", created)])
            yield from lines
            ready.set()
            hold.wait()
        finally:
            closed.append(True)

    monkeypatch.setattr(site.service.control, "iter_stdout", stdout)
    owner = gevent.spawn(first.watch)
    standby = None
    try:
        assert ready.wait(timeout=3)
        standby = gevent.spawn(second.watch)
        gevent.sleep(0.05)
        assert calls == [False, True]
        # 长连接空闲时，另一个 worker 能补读同一批日志且不重复计数。
        with site.service.monitor.synchronized() as progress:
            assert len(progress.starts) == 1 and list(progress.files) == [filename]
        archive(site.folder / filename)
        ready.clear()
        owner.kill()
        assert ready.wait(timeout=3)
        assert closed == [True]
        assert calls.count(True) == 2
        with model.database(site.workspace) as db:
            row = db.execute("SELECT starts,files FROM snapshot_stream").fetchone()
            assert len(json.loads(row[0])) == 1 and json.loads(row[1]) == {}
    finally:
        owner.kill()
        if standby is not None:
            standby.kill()


def test_live_snapshot_retry_without_more_output(site):
    from gevent import Timeout, sleep

    monitor = site.service.monitor
    kernel = site.client.application.extensions["core"]
    filename = "2026-12-18-08-01-02.zip"
    monitor._event("1#0000000001")
    monitor._event("2#0000000001", filename, False)
    archive(site.folder / filename)
    from core.signal import Signal

    kernel.dispatch(Signal("tick"))
    with Timeout(3):
        while True:
            with model.database(site.workspace) as db:
                if (
                    db.execute("SELECT files FROM snapshot_stream").fetchone()[0]
                    == "{}"
                ):
                    break
            sleep(0.05)
    with model.database(site.workspace) as db:
        assert (
            db.execute(
                "SELECT status FROM snapshot WHERE filename=?", (filename,)
            ).fetchone()[0]
            == "ready"
        )


def test_timeout_late_zip_and_duplicate_signals(site, monkeypatch):
    from common import events
    from core.signal import Signal
    from service import rcon_service

    kernel = site.client.application.extensions["core"]
    monkeypatch.setattr(kernel.control, "status", lambda: {"ready": True})
    monkeypatch.setattr(
        rcon_service, "create_snapshot", lambda cfg, name: {"accepted": True}
    )
    kernel.dispatch(
        Signal(
            "stdout",
            (
                "1",
                "[01:02:03] [T/INFO] [Server Utilities]: "
                "Suspended world saving in 2 dimensions for backup",
                False,
            ),
        )
    )
    result = site.client.post(BASE + "/create", json={"display_name": "late"})
    uid = result.json["data"]["id"]
    name = UUID(uid).hex + ".zip"

    def task():
        rows = site.client.get(BASE + "/list").json["data"]["snapshots"]
        return next(row for row in rows if row["id"] == uid)

    assert task()["status"] == "creating"
    with model.database(site.workspace) as db:
        db.execute("UPDATE snapshot_task SET submitted=unixepoch()-601")
    kernel.dispatch(Signal("tick"))
    assert task()["status"] == "failed"
    assert site.client.post(BASE + "/create").status_code == 202
    archive(site.folder / name)
    assert task()["status"] == "ready"
    assert task()["display_name"] == "late"
    with model.database(site.workspace) as db:
        assert [
            e["type"] for e in events.read_after(db, 0) if e["resource_id"] == uid
        ] == ["gtnh.snapshot.failed", "gtnh.snapshot.created"]


def test_migrate_orphan_waiting_counter(site):
    with model.database(site.workspace) as db:
        db.execute("ALTER TABLE snapshot_stream ADD COLUMN waiting INTEGER DEFAULT 0")
        db.execute(
            "INSERT INTO snapshot_stream VALUES (?, '1', '[]', '{}', 1)",
            (str(site.server),),
        )
    model.init_database(site.workspace)
    site.service.monitor.guard()


def test_core_queue_rejects_overlap_and_releases_after_error(site, monkeypatch):
    from core.kernel import Window
    from core.signal import Signal

    kernel = site.client.application.extensions["core"]
    entered, resume = gevent.event.Event(), gevent.event.Event()

    def create(metadata):
        entered.set()
        resume.wait(timeout=3)
        raise control.ControlConflict("test failure")

    monkeypatch.setattr(kernel, "_create", create)
    kernel.loop = gevent.spawn(kernel._run)
    first = gevent.spawn(site.client.post, BASE + "/create")
    try:
        assert entered.wait(timeout=2)
        assert kernel.window is Window.SUBMITTING
        assert submit(site, "create").json["code"] == 1103
        assert submit(site).json["code"] == 1103
        assert kernel.window is Window.SUBMITTING
        assert kernel.dispatch(Signal("snapshot.list"))["count"] == 1
        resume.set()
        assert first.get(timeout=3).json["code"] == 1103
        assert kernel.window is Window.IDLE
        assert finish(site)["state"] == "succeeded"
        with gevent.Timeout(2):
            while kernel.window is not Window.IDLE:
                gevent.sleep(0.01)
    finally:
        resume.set()
        kernel.loop.kill()


def test_lost_created_expires_without_releasing_concurrent_backup(site, monkeypatch):
    from common import events
    from core import snapshot_events
    from service import rcon_service

    monitor = site.service.monitor
    monkeypatch.setattr(site.service.control, "status", lambda: {"ready": True})
    monkeypatch.setattr(
        rcon_service, "create_snapshot", lambda cfg, name: {"accepted": True}
    )
    uid = site.client.post(BASE + "/create").json["data"]["id"]
    start = (
        "[01:02:03] [{}/INFO] [Server Utilities]: "
        "Suspended world saving in 2 dimensions for backup"
    )
    now = int(time.time())
    monkeypatch.setattr(snapshot_events, "time", lambda: now)
    monitor.parse("1", start.format("manual"), False)
    now += 590
    monitor.parse("2", start.format("auto"), False)
    with model.database(site.workspace) as db:
        db.execute("UPDATE snapshot_task SET submitted=unixepoch()-601")
    now += 11
    monitor.reconcile()
    restarted = create_app().extensions["core"].snapshot.monitor
    with pytest.raises(control.ControlConflict):
        restarted.guard()
    with restarted.synchronized() as progress:
        assert not progress.creating and progress.starts == [["auto", now - 11]]
    name = UUID(uid).hex + ".zip"
    archive(site.folder / name)
    restarted.parse(
        "3",
        "[01:12:04] [manual/INFO] [Server Utilities]: "
        f"Created /g/backups/{name} from /g/World",
        False,
    )
    with pytest.raises(control.ControlConflict):
        restarted.guard()
    now += 600
    restarted.guard()
    with model.database(site.workspace) as db:
        assert [
            e["type"] for e in events.read_after(db, 0) if e["resource_id"] == uid
        ] == ["gtnh.snapshot.failed", "gtnh.snapshot.created"]


def test_lost_created_and_missing_archive_expire_after_restart(site, monkeypatch):
    from core import snapshot_events

    monitor = site.service.monitor
    now = int(time.time())
    monkeypatch.setattr(snapshot_events, "time", lambda: now)
    monitor._event("1", thread="A")
    monitor._event("2", "missing.zip", thread="B")
    with pytest.raises(control.ControlConflict):
        monitor.guard()
    now += 601
    path = site.folder / "partial.zip"
    path.write_bytes(b"partial")
    restarted = create_app().extensions["core"].snapshot.monitor
    with pytest.raises(control.ControlConflict):
        restarted.guard()
    archive(path)
    restarted.guard()


def test_event_cursor_history_live_and_restore(site):
    url = "/api/v1/events"

    def page(query=""):
        response = site.client.get(url + query, headers={"X-Trace-ID": "event-test"})
        assert response.status_code == 200 and response.cache_control.no_store
        assert response.headers["X-Trace-ID"] == "event-test"
        return response.json["data"]

    for query in ("?limit=101", "?after=-1", "?token=x", "?after=0&after=1"):
        assert site.client.get(url + query).status_code in (400, 422)
    assert page()["latest"] == 0
    monitor = site.service.monitor
    for i in range(8):
        archive(site.folder / f"history{i}.zip")
    monitor._event("1", NAME, True)
    monitor.reconcile()
    assert page()["latest"] == 0
    filename = "2026-12-19-00-00-00.zip"
    archive(site.folder / filename)
    site.service.list_snapshots()
    monitor._event("2", filename)
    monitor._event("3", filename)
    assert page()["latest"] == 1
    op = finish(site)["operation_id"]
    assert not page()["events"]
    first = page("?after=0&limit=1")
    assert first["has_more"] and first["next_cursor"] == 1
    assert first["events"][0]["payload"]["source"] == "auto"
    event = page("?after=1")["events"][0]
    assert event["type"] == "gtnh.snapshot.restored" and event["resource_id"] == op
    with model.database(site.workspace) as db:
        db.execute("DELETE FROM event")
    assert page("?after=0")["reset"]
    assert page()["latest"] == 2
    assert page("?after=4")["reset"]


def test_commit_wakes_matching_subscribers_once(site):
    kernel = site.client.application.extensions["core"]
    calls = []

    def wake():
        with model.database(site.workspace) as db:
            calls.append(
                db.execute(
                    "SELECT count(*) FROM event WHERE type='test.topic'"
                ).fetchone()[0]
            )

    kernel.subscriptions.subscribe(("test.topic",), wake)
    with pytest.raises(RuntimeError):
        with kernel.subscriptions.transaction(model.database(site.workspace)) as (
            _,
            emit,
        ):
            emit("test.topic", "rolled-back")
            raise RuntimeError()
    assert not calls
    with kernel.subscriptions.transaction(model.database(site.workspace)) as (_, emit):
        emit("test.topic", "one")
        emit("test.topic", "two")
        assert not calls
    assert calls == [2]
    assert not kernel.start_check.is_set()


def test_idle_ticks_do_not_query_restore_or_snapshot_tasks(site, monkeypatch):
    from core.signal import Signal

    kernel = site.client.application.extensions["core"]
    monkeypatch.setattr(kernel.control, "_state", lambda: control.ContainerState())
    kernel.dispatch(Signal("server.observe"))
    kernel.dispatch(Signal("tick"))

    def unexpected():
        pytest.fail("空闲时不应查询任务")

    monkeypatch.setattr(site.service, "pending_start", unexpected)
    monkeypatch.setattr(site.service.monitor, "reconcile", unexpected)
    for _ in range(3):
        kernel.dispatch(Signal("tick"))
        kernel.dispatch(Signal("server.observe"))


def test_lifecycle_notification_correlation(site):
    from datetime import datetime, timezone

    from common import events

    handler = site.client.application.extensions["core"].lifecycle
    handler.parse(
        "2025-01-01T00:00:00Z",
        '[00:00:00] [Server thread/INFO]: Done (2s)! For help, type "help" or "?"',
        True,
    )
    uid = handler.track("server.start", None)
    handler.record(datetime.now(timezone.utc).isoformat(), "started")
    stop = handler.track("server.stop", None)
    stamp = datetime.now(timezone.utc).isoformat()
    handler.observe((stamp, False))
    handler.observe((stamp, False))
    handler.observe(("2099-01-02T00:00:00Z", True))
    with model.database(site.workspace) as db:
        rows = events.read_after(db, 0)
    assert [r["type"] for r in rows] == [
        "gtnh.server.started",
        "gtnh.server.stopped",
        "gtnh.server.crashed",
    ]
    assert rows[0]["payload"]["operation_ids"] == [uid]
    assert rows[1]["payload"]["operation_ids"] == [stop]


def test_legacy_point_restore_and_delete_across_layouts(site):
    first = finish(site)["operation_id"]
    legacy = site.workspace / "snapshot"
    site.service.root.rename(legacy)
    assert first in directory_ids(site)
    result = finish(site, snapshot_id=first)
    assert result["state"] == "succeeded"
    check_world(site.server, b"old")
    check_world(legacy / "directories" / first, b"old")
    check_world(
        site.server / ".gtnh-admin/directories" / result["operation_id"], b"new"
    )
    assert submit(site, "delete", snapshot_id=first).json["code"] == 0
    assert not (legacy / "directories" / first).exists()
    assert directory_ids(site) == {result["operation_id"]}


def test_nested_mount_rejected_before_stop(site, monkeypatch):
    from service import snapshot_points

    monkeypatch.setattr(
        site.service.control, "maintenance_service_state", lambda: "started"
    )
    monkeypatch.setattr(
        site.service.control,
        "stop_for_maintenance",
        lambda: pytest.fail("unexpected stop"),
    )
    monkeypatch.setattr(snapshot_points, "sys", SimpleNamespace(platform="linux"))
    original = Path.read_bytes
    # mountinfo 使用 Linux 分隔符，包括在 Windows 上模拟的子挂载。
    target = os.fsencode(site.service.root.resolve()) + b"/directories"

    def mountinfo(path):
        if path == Path("/proc/self/mountinfo"):
            return b"22 21 0:1 / " + target.replace(b" ", rb"\040") + b" rw"
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", mountinfo)
    result = finish(site)
    assert result["state"] == "failed" and "挂载" in result["error"]
    check_world(site.server, b"old")


def test_duplicate_checkpoint_locations_refuse_delete(site):
    op = finish(site)["operation_id"]
    duplicate = site.workspace / "snapshot/directories" / op
    duplicate.mkdir(parents=True)
    assert op not in directory_ids(site)
    assert submit(site, "delete", snapshot_id=op).json["code"] == 1202
    assert duplicate.is_dir()
    check_world(site.service.root / "directories" / op, b"old")


def test_legacy_point_rotation(site):
    old = finish(site)["operation_id"]
    site.service.root.rename(site.workspace / "snapshot")
    site.service.max_pre_restore = 1
    new = finish(site)["operation_id"]
    assert directory_ids(site) == {new}
    assert not (site.workspace / "snapshot/directories" / old).exists()
