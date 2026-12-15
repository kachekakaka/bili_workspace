
import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import task_routes
from app.task_routes import _sse_counts_changed, events
from tests.conftest import wait_terminal


def _fake_queue(count: int):
    return SimpleNamespace(change_count=lambda: count)


def test_sse_counts_changed_reports_first_frame():
    changed, library, export = _sse_counts_changed(
        _fake_queue(0), _fake_queue(0), last_library=-1, last_export=-1
    )
    assert changed is True
    assert (library, export) == (0, 0)


def test_sse_counts_unchanged_while_idle():
    changed, library, export = _sse_counts_changed(
        _fake_queue(3), _fake_queue(7), last_library=3, last_export=7
    )
    assert changed is False
    assert (library, export) == (3, 7)


def test_sse_counts_changed_on_library_update():
    changed, library, export = _sse_counts_changed(
        _fake_queue(4), _fake_queue(7), last_library=3, last_export=7
    )
    assert changed is True
    assert (library, export) == (4, 7)


def test_sse_counts_changed_on_export_update():
    changed, library, export = _sse_counts_changed(
        _fake_queue(3), _fake_queue(8), last_library=3, last_export=7
    )
    assert changed is True
    assert (library, export) == (3, 8)


def test_connected_tasks_receive_export_changes_without_new_downloads(client, monkeypatch):
    state = client.state_ref
    store = state.task_store
    queue = state.export_queue
    tasks = client.post("/api/download", json={
        "bvids": [f"BV{i:010d}" for i in range(901, 906)], "destination": "device",
    }).json()["data"]
    ids = [task["id"] for task in tasks]
    for key in ids:
        assert wait_terminal(queue, key)["status"] == "success"
    queue._flush_notifications()
    download, discard, expired, busy, missing = ids
    state.database.execute("DELETE FROM exports WHERE task_id=?", (missing,))
    monkeypatch.setattr(task_routes, "SSE_AUTH_HEARTBEAT_SECONDS", 0)
    notifications = []

    def notify():
        assert not store._export_locks
        notifications.append("device")
        queue.notify_repaired()

    monkeypatch.setitem(store.on_repair, "device", notify)

    async def observe():
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        request = Request({"type": "http", "app": client.app, "state": {
            "auth_context": {"user_id": store.default_owner_user_id(), "role": "admin"},
        }}, receive=receive)
        stream = (await events(request, destination="device")).body_iterator

        async def read():
            frame = await anext(stream)
            return {t["id"]: t for t in json.loads(frame.split("data: ", 1)[1])["tasks"]}

        initial = await read()
        assert not initial[missing]["export_available"]
        assert initial[download]["export_available"] and initial[download]["export_state"] == "preparing"
        store.prepare_export(download)
        store.prepare_export(download)
        assert (await read())[download]["export_state"] == "ready"
        assert len(notifications) == 1
        store.complete_export(download)
        store.discard_export(discard)
        state.database.execute("UPDATE exports SET expires_at=1 WHERE task_id IN (?,?)", (expired, busy))
        with monkeypatch.context() as patch:
            cleanup = store._cleanup_export_files
            patch.setattr(store, "_cleanup_export_files",
                          lambda row: ["busy"] if row["task_id"] == busy else cleanup(row))
            store._cleanup_exports()
            assert len(notifications) == 4
            store._cleanup_exports()
            assert len(notifications) == 4
        after = await read()
        assert [after[k]["export_state"] for k in ids[:-1]] == [
            "downloaded", "discarded", "expired", "cleanup_pending",
        ]
        assert not any(t["export_available"] for t in after.values())
        store.retry_export_cleanup(busy)
        assert (await read())[busy]["export_state"] == "expired"
        store.discard_export(discard)
        store.complete_export(download)
        store.retry_export_cleanup(busy)
        assert len(notifications) == 5
        monkeypatch.setattr(store, "list_task_records", lambda **_: pytest.fail("idle list read"))
        assert (await anext(stream)).startswith(": keepalive")
        await stream.aclose()

    asyncio.run(observe())
