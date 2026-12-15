from __future__ import annotations

import asyncio
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Request
from starlette.requests import ClientDisconnect

from app.catalog_store import _file_id
from app.routes import api_media_stream
from tests.conftest import wait_terminal


def test_compatible_route_uses_configured_media_tools(client, monkeypatch):
    state = client.state_ref
    calls = []

    def start(media_id, file_id, find_tool):
        calls.append((media_id, file_id, find_tool()))
        return {"id": "synthetic-transcode", "status": "queued"}

    monkeypatch.setattr(state.catalog_store, "start_compatible", start)
    response = client.post("/api/library/synthetic/compatible", json={"file_id": "original"})
    assert response.status_code == 200
    assert calls == [("synthetic", "original", state.config_store.get().bbdown_path() / "ffmpeg" / "bin" / "ffmpeg.exe")]


def test_progress_survives_group_changes_and_later_index_sync(client):
    _download_one(client, "BV0000000521")
    item = client.get("/api/library").json()["data"]["items"][0]
    progress_url = f"/api/library/{item['id']}/progress"
    assert client.put(progress_url, json={"file_id": item["primary_file_id"], "position_sec": 42, "duration_sec": 120}).status_code == 200
    assert client.patch(f"/api/groups/{item['group_id']}", json={"name": "保留进度"}).status_code == 200
    _download_one(client, "BV0000000522")
    client.state_ref.catalog_store.sync_index()
    detail = client.get(f"/api/library/{item['id']}").json()["data"]
    original = next(row for row in detail["files"] if row["id"] == item["primary_file_id"])
    assert original["watch_position"] == 42
    assert client.get("/api/library?watched=watching").json()["data"]["total"] == 1


def test_file_set_changes_keep_other_parts_progress_persisted(client):
    state = client.state_ref
    task = _download_one(client, "BV0000000523")
    item = client.get("/api/library").json()["data"]["items"][0]
    progress_url = f"/api/library/{item['id']}/progress"
    assert client.put(progress_url, json={"file_id": item["primary_file_id"], "position_sec": 42, "duration_sec": 120}).status_code == 200
    original = state.runtime.media_dir / task["files"][0]["path"]
    second = original.with_name("part-two.mp4")
    second.write_bytes(b"synthetic second part")
    added = {"path": second.relative_to(state.runtime.media_dir).as_posix(), "size": second.stat().st_size}
    state.index.patch_entry(task["key"], {"files": [*task["files"], added]})
    detail = client.get(f"/api/library/{item['id']}").json()["data"]
    retained = next(row for row in detail["files"] if row["id"] == item["primary_file_id"])
    assert retained["watch_position"] == 42
    other = next(row for row in detail["files"] if row["filename"] == second.name)
    assert client.put(progress_url, json={"file_id": other["id"], "position_sec": 17, "duration_sec": 120}).status_code == 200
    offline = second.with_suffix(".offline")
    second.rename(offline)
    state.index.patch_entry(task["key"], {"title": "temporary outage"})
    state.catalog_store.sync_index()
    offline.rename(second)
    state.catalog_store.retry_sync()
    detail = client.get(f"/api/library/{item['id']}").json()["data"]
    assert {row["id"]: row["watch_position"] for row in detail["files"]} == {
        retained["id"]: 42, other["id"]: 17,
    }
    assert detail["total_size"] == original.stat().st_size + second.stat().st_size
    state.index.patch_entry(task["key"], {"files": [added]})
    original.unlink()
    state.catalog_store.sync_index()
    reader = sqlite3.connect(f"file:{state.runtime.database_path.as_posix()}?mode=ro", uri=True)
    try:
        assert reader.execute("SELECT file_id,position_sec FROM watch_progress").fetchall() == [(other["id"], 17)]
    finally:
        reader.close()


def test_index_sync_checks_only_changed_files_and_keeps_concurrent_changes(client, monkeypatch):
    state = client.state_ref
    group = state.catalog_store.create_group("规模测试")
    for n in range(30):
        key = f"scale-{n}"
        path = state.runtime.media_dir / key / "demo.mp4"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"synthetic")
        state.index.put(key, title=key, path=key, files=[{"path": f"{key}/demo.mp4"}],
                        extra={"group_id": group["id"], "group": group["display_name"]})
    state.catalog_store.sync_index()
    calls = []
    original = state.index.get_valid

    def checked(key):
        calls.append(key)
        if key == "scale-0":
            state.index.patch_entry("scale-1", {"title": "concurrent"})
        return original(key)

    monkeypatch.setattr(state.index, "get_valid", checked)
    state.index.patch_entry("scale-0", {"title": "changed"})
    assert state.catalog_store.sync_index()["imported"] == 1
    assert calls == ["scale-0"]
    state.catalog_store.sync_index()
    assert calls == ["scale-0", "scale-1"]
    assert state.database.one("SELECT title FROM media WHERE source_key='scale-1'")["title"] == "concurrent"


def _download_one(client, bvid: str = "BV0000000501") -> dict:
    response = client.post(
        "/api/download",
        json={
            "items": [{"bvid": bvid, "title": "V0.5 媒体测试"}],
            "group": "媒体测试",
            "min_height": 1080,
        },
    )
    assert response.status_code == 200
    return wait_terminal(client.state_ref.queue, response.json()["data"][0]["id"])


def test_library_import_range_head_and_invalid_range(client):
    task = _download_one(client)
    assert task["status"] == "success"

    library = client.get("/api/library?page=1&page_size=10")
    assert library.status_code == 200
    item = library.json()["data"]["items"][0]
    assert item["title"] == "V0.5 媒体测试"
    file_id = item["primary_file_id"]

    ranged = client.get(
        f"/api/media/{file_id}/stream", headers={"Range": "bytes=1-3"}
    )
    assert ranged.status_code == 206
    assert ranged.content == b"ide"
    assert ranged.headers["content-range"] == "bytes 1-3/5"
    assert ranged.headers["accept-ranges"] == "bytes"

    head = client.head(f"/api/media/{file_id}/stream")
    assert head.status_code == 200
    assert head.headers["content-length"] == "5"
    assert head.content == b""

    invalid = client.get(
        f"/api/media/{file_id}/stream", headers={"Range": "bytes=99-100"}
    )
    assert invalid.status_code == 416
    assert invalid.headers["content-range"] == "bytes */5"


def test_watch_progress_and_library_filters(client):
    _download_one(client, "BV0000000502")
    item = client.get("/api/library?page=1&page_size=10").json()["data"]["items"][0]
    media_id = item["id"]
    file_id = item["primary_file_id"]

    progress = client.put(
        f"/api/library/{media_id}/progress",
        json={"file_id": file_id, "position_sec": 32, "duration_sec": 120},
    )
    assert progress.status_code == 200
    assert progress.json()["data"]["completed"] is False

    watching = client.get("/api/library?watched=watching").json()["data"]
    assert watching["total"] == 1
    assert client.get("/api/library?watched=unwatched").json()["data"]["total"] == 0
    assert client.get("/api/library?codec=hevc").json()["data"]["total"] == 1
    assert client.get("/api/library?codec=av1").json()["data"]["total"] == 0
    assert client.get("/api/library?min_height=2160").json()["data"]["total"] == 1
    assert client.get("/api/library?min_height=4320").json()["data"]["total"] == 0

    finished = client.put(
        f"/api/library/{media_id}/progress",
        json={"file_id": file_id, "position_sec": 118, "duration_sec": 120},
    )
    assert finished.json()["data"]["completed"] is True
    assert client.get("/api/library?watched=completed").json()["data"]["total"] == 1


def test_group_rename_is_logical_and_survives_index_resync(client):
    task = _download_one(client, "BV0000000503")
    old_output = task["output_path"]
    groups = client.get("/api/groups").json()["data"]["records"]
    group = next(item for item in groups if item["display_name"] == "媒体测试")

    renamed = client.patch(
        f"/api/groups/{group['id']}", json={"name": "重命名后的媒体组"}
    )
    assert renamed.status_code == 200
    client.state_ref.catalog_store.sync_index(force=True)

    entry = client.state_ref.index.get("BV0000000503")
    assert entry["group"] == "重命名后的媒体组"
    assert entry["path"] == old_output
    result = client.get(f"/api/library?group_id={group['id']}").json()["data"]
    assert result["total"] == 1
    assert result["items"][0]["group_name"] == "重命名后的媒体组"


def test_task_list_is_compact_but_detail_remains_complete(client):
    task = _download_one(client, "BV0000000504")
    listed = client.get("/api/tasks").json()["data"]
    row = next(item for item in listed if item["id"] == task["id"])
    assert "log_tail" not in row
    assert "files" not in row
    assert "selected_tracks" not in row
    assert row["total_size"] == 5

    detail = client.get(f"/api/tasks/{task['id']}").json()["data"]
    assert detail["files"]
    assert "log_tail" in detail


def _source(client):
    _download_one(client)
    row = client.get("/api/library").json()["data"]["items"][0]
    return row["id"], row["primary_file_id"]


def _submit(client, media_id, file_id):
    response = client.post(f"/api/library/{media_id}/compatible", json={"file_id": file_id})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _join_copy(client, job):
    for thread in threading.enumerate():
        if thread.name == "transcode-" + job["id"]:
            thread.join(5)
            assert not thread.is_alive()
    return client.get("/api/transcodes/" + job["id"]).json()["data"]


def test_concurrent_generation_reuses_active_job_and_checks_actual_volume(client, monkeypatch):
    media_id, file_id = _source(client)
    catalog = client.state_ref.catalog_store
    entered, release = threading.Event(), threading.Event()
    original = catalog.resolve_media_file(file_id)[1]
    part = original.with_name("second.mp4")
    part.write_bytes(b"part two")
    key = catalog.resolve_media_file(file_id)[0]["source_key"]
    entry = catalog.index.get(key)
    catalog.index.patch_entry(key, {"files": [*entry["files"], {
        "path": part.relative_to(catalog.runtime.media_dir).as_posix(), "size": 8,
    }]})
    parts = catalog.media_detail(media_id, "local")["files"]
    other = next(f["id"] for f in parts if f["id"] != file_id)
    calls, volumes = [], []
    free = True

    def space(path):
        volumes.append(path)
        if not free or path != catalog.runtime.cache_dir:
            raise ValueError("空间不足")

    def encode(tool, source, output):
        calls.append(source)
        entered.set()
        assert release.wait(5)
        output.write_bytes(b"copy")

    monkeypatch.setattr(catalog, "_check_space", space)
    monkeypatch.setattr(catalog, "_encode_copy", encode)
    barrier = threading.Barrier(2)

    def submit():
        barrier.wait(5)
        return _submit(client, media_id, file_id)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = [result.result(5) for result in [pool.submit(submit), pool.submit(submit)]]
        assert entered.wait(5) and one["id"] == two["id"]
        queued = _submit(client, media_id, other)
        assert queued["status"] == "queued" and queued["id"] != one["id"]
        free = False
        with monkeypatch.context() as patch:
            patch.setattr("app.routes.find_ffmpeg", lambda _: None)
            assert _submit(client, media_id, other)["id"] == queued["id"]
            assert _submit(client, media_id, file_id)["id"] == one["id"]
        detail = client.get(f"/api/library/{media_id}").json()["data"]
        assert {j["source_file_id"]: j["status"] for j in detail["active_transcodes"]} == {
            file_id: "running", other: "queued",
        }
    finally:
        release.set()
    assert _join_copy(client, one)["status"] == "success"
    assert "空间不足" in _join_copy(client, queued)["error"]
    assert volumes == [catalog.runtime.cache_dir] * 3 and calls == [original]
    assert client.post(f"/api/library/{media_id}/compatible", json={"file_id": file_id}).status_code == 409
    assert catalog.database.one("SELECT COUNT(*) AS n FROM transcodes")["n"] == 2


def _legacy_copy(catalog, media_id, source_id):
    relative = f"compatible/{media_id}/{source_id}.browser.mp4"
    path = catalog.runtime.cache_dir / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(b"previous")
    file_id = _file_id("cache", relative)
    catalog.database.execute(
        "INSERT INTO media_files(id,media_id,storage,relative_path,filename,size,kind,created_at) "
        "VALUES(?,?,'cache',?,?,8,'compatible',1)", (file_id, media_id, relative, path.name),
    )
    for index, user in enumerate(("alice", "bob")):
        catalog.save_progress(user, media_id, source_id, 10 + index, 120)
        catalog.save_progress(user, media_id, file_id, 42 + index, 120)
    return file_id, path


def _assert_positions(catalog, media_id, source_id, copy_id):
    for index, user in enumerate(("alice", "bob")):
        files = catalog.media_detail(media_id, user)["files"]
        assert len(files) == 2
        assert {f["id"]: f["watch_position"] for f in files} == {
            source_id: 10 + index, copy_id: 42 + index,
        }


@pytest.mark.parametrize("fault", ["encoder", "empty", "rename", "statement", "commit"])
def test_failed_regeneration_keeps_previous_bytes_and_connection(client, monkeypatch, fault):
    media_id, source_id = _source(client)
    catalog = client.state_ref.catalog_store
    copy_id, old_path = _legacy_copy(catalog, media_id, source_id)
    db = catalog.database
    denied = []

    def authorize(action, name, *args):
        if (fault == "commit" and action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT"
                and threading.current_thread().name.startswith("transcode-")):
            denied.append(name)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def run(argv, **kwargs):
        Path(argv[-1]).write_bytes(b"" if fault == "empty" else b"incomplete")
        return SimpleNamespace(returncode=int(fault == "encoder"), stdout="", stderr="encoder failed")

    if fault == "rename":
        rename = Path.rename

        def refuse_publish(path, destination):
            if path.parent.name == "compatible-work":
                raise PermissionError("rename denied")
            return rename(path, destination)

        monkeypatch.setattr(Path, "rename", refuse_publish)

    if fault == "statement":
        db.execute("CREATE TEMP TRIGGER fail_copy BEFORE UPDATE OF relative_path ON media_files "
                   "BEGIN SELECT RAISE(ABORT, 'registration failed'); END")
    monkeypatch.setattr("app.catalog_store.subprocess.run", run)
    db.connection.set_authorizer(authorize)
    try:
        job = _join_copy(client, _submit(client, media_id, source_id))
        assert job["status"] == "failed", job
        assert denied == (["COMMIT"] if fault == "commit" else [])
    finally:
        db.connection.set_authorizer(None)
    assert not db.connection.in_transaction
    with db.transaction() as connection:
        connection.execute("UPDATE media SET title='database usable' WHERE id=?", (media_id,))
    assert db.one("SELECT title FROM media WHERE id=?", (media_id,))["title"] == "database usable"
    assert client.get(f"/api/media/{source_id}/stream").content == b"video"
    assert client.get(f"/api/media/{copy_id}/download").content == b"previous"
    assert list(old_path.parent.iterdir()) == [old_path]
    assert not list((catalog.runtime.cache_dir / "compatible-work").iterdir())
    _assert_positions(catalog, media_id, source_id, copy_id)


def test_copy_is_pinned_for_range_and_replaced_in_place(client, monkeypatch):
    media_id, source_id = _source(client)
    catalog = client.state_ref.catalog_store
    copy_id, old_path = _legacy_copy(catalog, media_id, source_id)
    url = f"/api/media/{copy_id}/stream"
    old_etag = client.head(url).headers["etag"]
    scope = {"type": "http", "method": "GET", "app": client.app, "asgi": {"spec_version": "2.4"},
             "query_string": b"v=legacy", "headers": [(b"range", b"bytes=1-4")]}
    with ThreadPoolExecutor(max_workers=1) as pool:
        with catalog.mutation_lock:
            response = pool.submit(api_media_stream, Request(scope), copy_id).result(5)
    interrupted = api_media_stream(Request(scope), copy_id)
    monkeypatch.setattr(catalog, "_encode_copy", lambda tool, source, output: output.write_bytes(b"new stream"))
    job = _join_copy(client, _submit(client, media_id, source_id))
    assert job["status"] == "success" and job["output_file_id"] == copy_id
    messages = []

    async def send(message):
        messages.append(message)

    asyncio.run(response(scope, None, send))
    assert response.status_code == 206 and response.headers["etag"] == old_etag
    assert b"".join(m.get("body", b"") for m in messages) == b"revi"

    async def disconnect(message):
        raise BrokenPipeError("client disconnected before first chunk")

    with pytest.raises(ClientDisconnect):
        asyncio.run(interrupted(scope, None, disconnect))
    assert interrupted.handle.closed
    assert not old_path.exists()
    fresh = next(f for f in catalog.media_detail(media_id, "alice")["files"] if f["id"] == copy_id)
    assert fresh["content_version"] == job["id"] and fresh["filename"] == old_path.name
    assert fresh["size"] == len(b"new stream")
    assert client.get(url + "?v=legacy", headers={"Range": "bytes=1-4"}).status_code == 409
    new_url = url + "?v=" + job["id"]
    current = client.head(new_url)
    assert current.headers["etag"] != old_etag and not current.content
    ranged = client.get(new_url, headers={"Range": "bytes=1-4", "If-Range": current.headers["etag"]})
    assert ranged.status_code == 206 and ranged.content == b"ew s"
    assert client.get(url, headers={"Range": "bytes=100-"}).status_code == 416
    for path in (url, f"/api/media/{copy_id}/download"):
        full = client.get(path, headers={"Range": "bytes=1-4", "If-Range": old_etag})
        assert full.status_code == 200 and full.content == b"new stream"
    assert client.post(f"/api/library/{media_id}/compatible", json={"file_id": copy_id}).status_code == 409
    _assert_positions(catalog, media_id, source_id, copy_id)


def test_failed_worker_releases_slot_and_repairs_status(client, monkeypatch):
    media_id, source_id = _source(client)
    catalog = client.state_ref.catalog_store
    execute = catalog.database.execute
    start = threading.Thread.start

    def refuse_failure(sql, params=()):
        if "UPDATE transcodes SET status='failed'" in sql:
            raise sqlite3.OperationalError("write unavailable")
        return execute(sql, params)

    def fail_thread(thread):
        if thread.name.startswith("transcode-"):
            raise RuntimeError("thread start failed")
        return start(thread)

    with monkeypatch.context() as patch:
        patch.setattr(catalog.database, "execute", refuse_failure)
        patch.setattr(threading.Thread, "start", fail_thread)
        job = _submit(client, media_id, source_id)
        assert job["status"] == "failed" and "thread start failed" in job["error"]
    monkeypatch.setattr(catalog, "_encode_copy", lambda tool, source, output: output.write_bytes(b"copy"))
    next_job = _join_copy(client, _submit(client, media_id, source_id))
    assert next_job["status"] == "success" and next_job["id"] != job["id"]
    assert catalog.database.one("SELECT status FROM transcodes WHERE id=?", (job["id"],))["status"] == "failed"


def test_interrupted_work_is_cleaned_without_removing_current_copy(client, monkeypatch):
    media_id, source_id = _source(client)
    catalog = client.state_ref.catalog_store
    copy_id, old_path = _legacy_copy(catalog, media_id, source_id)
    paths = []
    for index, folder in enumerate([catalog.runtime.cache_dir / "compatible-work", old_path.parent]):
        folder.mkdir(parents=True, exist_ok=True)
        job_id = f"tr_{index:020d}"
        paths.append(folder / f"{job_id}.mp4")
        paths[-1].write_bytes(b"interrupted")
        catalog.database.execute(
            "INSERT INTO transcodes(id,media_id,source_file_id,status,created_at) VALUES(?,?,?,'running',1)",
            (job_id, media_id, source_id),
        )
    catalog._recover_transcodes()
    assert all(not path.exists() for path in paths)
    assert old_path.read_bytes() == b"previous"
    assert catalog.database.one("SELECT count(*) AS n FROM transcodes WHERE status='failed'")["n"] == 2
    _assert_positions(catalog, media_id, source_id, copy_id)
    monkeypatch.setattr(catalog, "_encode_copy", lambda tool, source, output: output.write_bytes(b"new"))
    assert _join_copy(client, _submit(client, media_id, source_id))["status"] == "success"


def test_part_removal_only_invalidates_its_own_conversion(client, monkeypatch):
    media_id, source_id = _source(client)
    catalog = client.state_ref.catalog_store
    row, source = catalog.resolve_media_file(source_id)
    key = row["source_key"]
    second = source.with_name("extra.mp4")
    second.write_bytes(b"part two")
    extra = {"path": second.relative_to(catalog.runtime.media_dir).as_posix(), "size": 8}
    entry = catalog.index.get(key)
    catalog.index.patch_entry(key, {"files": [*entry["files"], extra]})
    other = next(f for f in catalog.media_detail(media_id, "local")["files"] if f["id"] != source_id)
    calls = []

    def encode(tool, path, output):
        calls.append(path)
        output.write_bytes(b"new")

    monkeypatch.setattr(catalog, "_encode_copy", encode)
    with catalog._transcode_lock:
        first_job = _submit(client, media_id, source_id)
        second_job = _submit(client, media_id, other["id"])
        catalog.index.patch_entry(key, {"files": entry["files"], "title": "renamed"})
        detail = catalog.media_detail(media_id, "local")
        assert [j["id"] for j in detail["active_transcodes"]] == [first_job["id"]]
    assert _join_copy(client, first_job)["status"] == "success"
    assert _join_copy(client, second_job)["status"] == "failed"
    assert calls == [source]
