from __future__ import annotations

import sqlite3

from tests.conftest import wait_terminal


def test_compatible_route_uses_configured_media_tools(client, monkeypatch):
    state = client.state_ref
    calls = []

    def start(media_id, file_id, ffmpeg):
        calls.append((media_id, file_id, ffmpeg))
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
