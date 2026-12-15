from __future__ import annotations

import asyncio
import sqlite3
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from starlette.requests import Request

from app.media_stream import CHUNK_SIZE, file_response
from tests.conftest import wait_terminal


def _synthetic_package(state, task_id):
    store = state.task_store
    files = []
    for n in (1, 2):
        relative = f"{task_id}/part-{n}.mp4"
        path = store.export_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"synthetic-{n}".encode())
        files.append({"path": relative})
    task = {"id": task_id, "key": task_id, "title": task_id, "status": "success", "files": files, "output_path": task_id}
    store.register_export_task(task)
    return task


def test_concurrent_export_preparation_publishes_one_complete_zip(client, monkeypatch):
    store = client.state_ref.task_store
    task = _synthetic_package(client.state_ref, "parallel-package")
    entered = threading.Event()
    release = threading.Event()
    second_started = threading.Event()
    writes = []
    original = zipfile.ZipFile.write

    def write(archive, source, **kwargs):
        writes.append(str(source))
        entered.set()
        assert release.wait(5)
        return original(archive, source, **kwargs)

    def prepare_second():
        second_started.set()
        return store.prepare_export(task["id"], task)

    monkeypatch.setattr(zipfile.ZipFile, "write", write)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(store.prepare_export, task["id"], task)
        try:
            assert entered.wait(5)
            assert store.export_record(task["id"])["state"] == "preparing"
            assert not list((store.export_root / "packages" / task["id"]).glob("*.zip"))
            second = workers.submit(prepare_second)
            assert second_started.wait(5)
        finally:
            release.set()
        one, two = first.result(5), second.result(5)
    assert one == two
    assert len(writes) == 2
    with zipfile.ZipFile(store.export_root / one["relative_path"]) as archive:
        assert archive.testzip() is None
        assert [archive.read(name) for name in archive.namelist()] == [b"synthetic-1", b"synthetic-2"]
    assert not store._export_locks


def test_failed_packaging_retains_sources_and_can_retry(client, monkeypatch):
    store = client.state_ref.task_store
    task = _synthetic_package(client.state_ref, "failed-package")
    with monkeypatch.context() as scoped:
        def fail(*args, **kwargs):
            raise OSError("synthetic disk failure")
        scoped.setattr(zipfile.ZipFile, "write", fail)
        with pytest.raises(OSError, match="disk failure"):
            store.prepare_export(task["id"], task)
    assert store.export_record(task["id"])["state"] == "preparing"
    assert all((store.export_root / item["path"]).is_file() for item in task["files"])
    assert not list((store.export_root / "packages" / task["id"]).iterdir())
    assert store.prepare_export(task["id"], task)["state"] == "ready"


def test_discarded_export_cannot_be_revived_by_old_success_snapshot(client):
    store = client.state_ref.task_store
    task = _synthetic_package(client.state_ref, "discarded-package")
    store.discard_export(task["id"])
    with pytest.raises(ValueError, match="已清理"):
        store.prepare_export(task["id"], task)
    queued = {**task, "status": "queued"}
    store.register_export_task(queued)
    with pytest.raises(ValueError, match="尚未下载完成"):
        store.prepare_export(task["id"], task)


def test_old_transfer_completion_does_not_clean_retried_export(client):
    store = client.state_ref.task_store
    task = _synthetic_package(client.state_ref, "retried-package")
    previous = store.prepare_export(task["id"], task)
    store.register_export_task(task)
    current = store.prepare_export(task["id"], task)
    assert current["created_at"] != previous["created_at"]
    store.complete_export(task["id"], expected_created_at=previous["created_at"])
    assert store.export_record(task["id"])["state"] == "ready"
    assert (store.export_root / current["relative_path"]).is_file()


def test_expiry_rechecks_renewed_export_after_waiting_for_preparation(client):
    store = client.state_ref.task_store
    task = _synthetic_package(client.state_ref, "renewed-package")
    before_preparation = store.export_record(task["id"])["created_at"]
    store.database.execute("UPDATE exports SET expires_at=? WHERE task_id=?", (before_preparation - 1, task["id"]))
    ready = store.prepare_export(task["id"], task)
    store._expire_export_if_due(task["id"], before_preparation)
    assert store.export_record(task["id"])["state"] == "ready"
    assert (store.export_root / ready["relative_path"]).is_file()


def _request(method: str = "GET") -> Request:
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": "/download",
            "raw_path": b"/download",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("test", 80),
        }
    )


def test_device_registration_precedes_execution_and_inactive_cleanup_is_local(client, monkeypatch):
    state = client.state_ref
    store = state.task_store
    body = {"bvids": ["BV0000000570"], "destination": "device"}
    with monkeypatch.context() as patch:
        def unavailable(*_args):
            raise sqlite3.OperationalError("disk busy")

        patch.setattr(store, "register_task_batch", unavailable)
        assert client.post("/api/download", json=body).status_code == 500
        assert not state.export_queue.list_tasks()

    original = state.export_queue.enqueue
    def finish_before_return(*args, **kwargs):
        tasks = original(*args, **kwargs)
        assert wait_terminal(state.export_queue, tasks[0]["id"])["status"] == "success"
        state.export_queue._flush_notifications()
        return tasks

    monkeypatch.setattr(state.export_queue, "enqueue", finish_before_return)
    first = client.post("/api/download", json=body).json()["data"][0]["id"]
    assert client.get(f"/api/exports/{first}/download").content == b"video"
    second = client.post("/api/download", json=body).json()["data"][0]["id"]
    current = store.prepare_export(second)
    assert client.post(f"/api/enhancements/tasks/{first}/delete", json={}).status_code == 200
    task = state.export_queue.get_task(second)
    assert state.export_index.get_valid(task["_queue_key"])["path"] == task["output_path"]
    assert store.export_record(second)["expires_at"] == current["expires_at"]
    assert client.get(f"/api/exports/{second}/download").content == b"video"


def test_late_cleanup_only_removes_owned_output(client, monkeypatch):
    state = client.state_ref
    store = state.task_store
    body = {"bvids": ["BV0000000571"], "destination": "device"}
    def create():
        task_id = client.post("/api/download", json=body).json()["data"][0]["id"]
        result = wait_terminal(state.export_queue, task_id)
        state.export_queue._flush_notifications()
        store.prepare_export(task_id)
        return result

    old = create()
    with monkeypatch.context() as patch:
        patch.setattr(store, "_cleanup_export_files", lambda _: ["busy"])
        assert client.get(f"/api/exports/{old['id']}/download").content == b"video"
    newer = create()
    store.retry_export_cleanup(old["id"])
    assert not (store.export_root / old["output_path"]).exists()
    assert state.export_index.get_valid(newer["_queue_key"])["path"] == newer["output_path"]
    assert client.get(f"/api/exports/{newer['id']}/download").content == b"video"


def test_one_failed_cleanup_does_not_delay_other_exports(client, monkeypatch):
    store = client.state_ref.task_store
    for task_id in ("busy", "available"):
        store.register_export_task({"id": task_id, "key": task_id})
    store.database.execute("UPDATE exports SET expires_at=1")
    cleanup = store._cleanup_export_files

    def busy(row):
        if row["task_id"] == "busy":
            raise PermissionError("busy")
        return cleanup(row)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_cleanup_export_files", busy)
        store._cleanup_exports()
    assert store.export_record("available")["state"] == "expired"
    assert store.export_record("busy")["state"] == "cleanup_pending"
    assert store.export_record("busy")["cleanup_target_state"] == "expired"
    store._cleanup_exports()
    assert store.export_record("busy")["state"] == "expired"


def test_reject_delete_active_before_discard_and_retry_evicted_record(client, monkeypatch):
    state = client.state_ref
    queue = state.export_queue
    queue.max_history = 1
    runner = queue.runner
    release = threading.Event()

    def paused_runner(*args, **kwargs):
        assert release.wait(10)
        return runner(*args, **kwargs)

    paused_runner.supports_info = True
    paused_runner.supports_quality_output = True
    monkeypatch.setattr(queue, "runner", paused_runner)
    task = client.post("/api/download", json={"bvids": ["BV0000000572"], "destination": "device"}).json()["data"][0]
    task_id = task["id"]
    action = f"/api/enhancements/tasks/{task_id}"
    try:
        assert client.post(action + "/delete", json={}).status_code == 409
        assert state.task_store.export_record(task_id)["state"] == "preparing"
    finally:
        release.set()
    assert wait_terminal(queue, task_id)["status"] == "success"
    queue._flush_notifications()
    assert client.get(f"/api/exports/{task_id}/download").content == b"video"
    other = client.post("/api/download", json={"bvids": ["BV0000000573"], "destination": "device"}).json()["data"][0]
    assert wait_terminal(queue, other["id"])["status"] == "success"
    assert queue.get_task(task_id) is None
    assert client.post(action + "/retry", json={}).status_code == 200
    assert wait_terminal(queue, task_id)["status"] == "success"
    assert client.post(f"/api/enhancements/tasks/{other['id']}/delete", json={}).status_code == 200
    assert state.task_store.task_record(other["id"]) is None


def test_recover_only_incomplete_export_and_keep_original_deadline(client):
    state = client.state_ref
    task_id = client.post("/api/download", json={
        "bvids": ["BV0000000574"], "destination": "device",
    }).json()["data"][0]["id"]
    assert wait_terminal(state.export_queue, task_id)["status"] == "success"
    state.export_queue._flush_notifications()
    store = state.task_store
    original_expiry = store.export_record(task_id)["expires_at"]
    state.database.execute("DELETE FROM exports WHERE task_id=?", (task_id,))
    store.recover_exports()
    assert store.export_record(task_id)["expires_at"] == original_expiry
    expiry = original_expiry - 10
    state.database.execute(
        "UPDATE exports SET task_payload_json=?,expires_at=? WHERE task_id=?",
        ('{"status":"queued"}', expiry, task_id),
    )
    store.recover_exports()
    assert store.export_task_payload(task_id)["status"] == "success"
    assert store.export_record(task_id)["expires_at"] == expiry
    store.discard_export(task_id)
    store.recover_exports()
    assert store.export_record(task_id)["state"] == "discarded"


def test_device_export_full_transfer_cleans_temporary_artifacts(client):
    response = client.post(
        "/api/download",
        json={
            "items": [{"bvid": "BV0000000510", "title": "导出到当前设备"}],
            "destination": "device",
            "min_height": 1080,
        },
    )
    assert response.status_code == 200
    task_id = response.json()["data"][0]["id"]
    task = wait_terminal(client.state_ref.export_queue, task_id)
    assert task["status"] == "success"
    queue_key = str(task["_queue_key"])
    assert queue_key != task["source_key"]
    assert client.state_ref.export_index.get(queue_key) is not None

    prepared = client.post(f"/api/exports/{task_id}/prepare")
    assert prepared.status_code == 200
    record = client.state_ref.task_store.export_record(task_id)
    package = client.state_ref.task_store.export_root / record["relative_path"]
    assert package.is_file()

    downloaded = client.get(f"/api/exports/{task_id}/download")
    assert downloaded.status_code == 200
    assert downloaded.content == b"video"
    assert downloaded.headers["accept-ranges"] == "none"
    assert downloaded.headers["cache-control"] == "private, no-store"

    final = client.state_ref.task_store.export_record(task_id)
    assert final["state"] == "downloaded"
    assert not package.exists()
    assert client.state_ref.export_index.get(queue_key) is None
    assert client.get(f"/api/exports/{task_id}/download").status_code == 410


def test_active_device_export_blocks_duplicate_until_cleaned(client):
    body = {
        "bvids": ["BV0000000511"],
        "destination": "device",
        "min_height": 1080,
    }
    first = client.post("/api/download", json=body)
    task_id = first.json()["data"][0]["id"]
    wait_terminal(client.state_ref.export_queue, task_id)
    duplicate = client.post("/api/download", json=body)
    assert duplicate.status_code == 409

    assert client.delete(f"/api/exports/{task_id}").status_code == 200
    replacement = client.post("/api/download", json=body)
    assert replacement.status_code == 200


def test_interrupted_stream_does_not_call_cleanup(tmp_path: Path):
    path = tmp_path / "large.bin"
    path.write_bytes(b"x" * (CHUNK_SIZE * 2 + 17))
    calls: list[str] = []
    response = file_response(
        _request(),
        path,
        media_type="application/octet-stream",
        filename="large.bin",
        attachment=True,
        allow_range=False,
        on_complete=lambda: calls.append("done"),
    )

    async def consume_one_chunk() -> None:
        iterator = response.body_iterator
        chunk = await anext(iterator)
        assert len(chunk) == CHUNK_SIZE
        await iterator.aclose()

    asyncio.run(consume_one_chunk())
    assert calls == []
    assert path.is_file()


def test_complete_stream_calls_cleanup_once_and_head_never_calls_it(tmp_path: Path):
    path = tmp_path / "small.bin"
    path.write_bytes(b"abcdef")
    calls: list[str] = []
    response = file_response(
        _request(),
        path,
        media_type="application/octet-stream",
        filename="small.bin",
        attachment=True,
        allow_range=False,
        on_complete=lambda: calls.append("done"),
    )

    async def consume_all() -> bytes:
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk)
        return b"".join(chunks)

    assert asyncio.run(consume_all()) == b"abcdef"
    assert calls == ["done"]

    head = file_response(
        _request("HEAD"),
        path,
        media_type="application/octet-stream",
        filename="small.bin",
        attachment=True,
        allow_range=False,
        on_complete=lambda: calls.append("head"),
    )
    assert head.status_code == 200
    assert calls == ["done"]
