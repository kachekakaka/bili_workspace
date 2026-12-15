from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from app.path_safety import resolve_under
from tests.conftest import wait_terminal
from tests.test_creator_imports import _video, _wait_for


def _downloaded_media(client, bvid: str) -> tuple[dict, Path]:
    created = client.post(
        "/api/download",
        json={"items": [{"bvid": bvid, "title": f"删除测试 {bvid}"}], "min_height": 0},
    ).json()["data"][0]
    assert wait_terminal(client.state_ref.queue, created["id"])["status"] == "success"
    client.state_ref.catalog_store.sync_index(force=True)
    listing = client.get(
        "/api/enhancements/library",
        params={"q": bvid},
    ).json()["data"]["items"]
    assert len(listing) == 1
    media = listing[0]
    entry = client.state_ref.index.get(str(media["source_key"]))
    assert entry is not None
    target = resolve_under(client.tmp_env.download_dir, str(entry["path"]))
    return media, target


@pytest.mark.parametrize("delete_files", [False, True])
def test_import_respects_manual_deletion_while_waiting_for_capacity(client, monkeypatch, delete_files):
    state = client.state_ref
    manager = state.creator_imports
    items = [_video(61, 190), _video(62, 180)]
    manager._page_loader = lambda *_: {"items": items, "pages": 1, "total": 2}
    manager._profile_loader = lambda _: {}
    waiting, release = threading.Event(), threading.Event()
    capacity = state.queue.import_capacity

    def limited(ids):
        if not release.is_set():
            waiting.set()
            return set(), 1
        return capacity(ids)

    monkeypatch.setattr(state.queue, "import_capacity", limited)
    job, _ = manager.start(uid="123456", owner_user_id=state.task_store.default_owner_user_id(),
                           group_id="", min_height=0)
    assert waiting.wait(3)
    media, target = _downloaded_media(client, items[0]["bvid"])
    response = client.delete(f"/api/library/{media['id']}", params={"delete_files": delete_files})
    assert response.status_code == 200 and target.exists() != delete_files
    release.set()
    result = _wait_for(manager, job["id"], {"completed"})
    assert result["skipped_deleted"] == result["queued"] == 1
    assert result["processed"] == 2
    tasks = state.queue.list_tasks()
    assert sorted(task["bvid"] for task in tasks) == [item["bvid"] for item in items]
    assert wait_terminal(state.queue, next(t["id"] for t in tasks if t["bvid"] == items[1]["bvid"]))["status"] == "success"


def test_keep_files_commits_catalog_tags_and_tombstone_together(client) -> None:
    media, target = _downloaded_media(client, "BVKEEPFILES01")
    client.state_ref.tag_store.set_tags(media["source_key"], ["夯"])

    response = client.delete(
        f"/api/library/{media['id']}",
        params={"delete_files": "false"},
    )

    assert response.status_code == 200, response.text
    assert target.is_dir()
    assert client.state_ref.database.one(
        "SELECT id FROM media WHERE id=?",
        (media["id"],),
    ) is None
    assert client.state_ref.tag_store.tags_for_keys([media["source_key"]])[
        media["source_key"]
    ] == []
    tombstone = client.state_ref.deletion_store.for_keys([media["source_key"]])[
        media["source_key"]
    ]
    assert tombstone["files_deleted"] is False


def test_backup_and_search_cannot_undo_keep_files_decision(client, monkeypatch):
    key = "BVKEEPFILE02"
    media, target = _downloaded_media(client, key)
    state = client.state_ref
    assert client.delete(f"/api/library/{media['id']}", params={"delete_files": "false"}).status_code == 200
    state.index.path.unlink()
    state.catalog_store.sync_index()
    monkeypatch.setattr("app.routes.search_videos", lambda *_args, **_kwargs: {
        "items": [{"bvid": key, "title": "kept"}], "page": 1, "pages": 1, "total": 1,
    })
    item = client.get("/api/search", params={"q": "kept", "fresh": True}).json()["data"]["items"][0]
    assert item["local_status"] == "deleted" and target.exists()
    assert state.index.get(key) is None
    assert state.deletion_store.for_keys([key])[key]["files_deleted"] is False
    assert state.catalog_store.media_detail(media["id"], "local") is None
    # Exercise the whole import, including the check just before publication.
    manager = state.creator_imports
    manager._page_loader = lambda *_: {"items": [{"bvid": key}], "pages": 1, "total": 1}
    manager._profile_loader = lambda _: {}
    job, _ = manager.start(uid="123456", owner_user_id=state.task_store.default_owner_user_id(),
                           group_id="", min_height=0)
    result = _wait_for(manager, job["id"], {"completed"})
    assert result["skipped_deleted"] == result["processed"] == 1
    assert result["queued"] == result["failed_count"] == 0
    assert len(state.queue.list_tasks()) == 1
    assert state.deletion_store.for_keys([key]) and target.is_dir()
    with monkeypatch.context() as patch:
        from tests.conftest import failing_runner

        patch.setattr(state.queue, "runner", failing_runner)
        failed = client.post("/api/download", json={"bvids": [key], "force": True})
        assert wait_terminal(state.queue, failed.json()["data"][0]["id"])["status"] == "failed"
    assert state.deletion_store.for_keys([key]) and target.is_dir()
    response = client.post("/api/download", json={"bvids": [key], "force": True, "min_height": 0})
    assert wait_terminal(state.queue, response.json()["data"][0]["id"])["status"] == "success"
    state.catalog_store.sync_index()
    assert not state.deletion_store.for_keys([key])


def test_partial_file_failure_does_not_commit_logical_delete_and_can_retry(
    client,
    monkeypatch,
) -> None:
    media, target = _downloaded_media(client, "BVPARTFAIL01")
    client.state_ref.tag_store.set_tags(media["source_key"], ["夯"])
    original = client.state_ref.index.remove_entry_and_files

    def remove_one_file_then_fail(key: str) -> bool:
        entry = client.state_ref.index.get(key)
        assert entry is not None
        first = resolve_under(
            client.tmp_env.download_dir,
            str(entry["files"][0]["path"]),
        )
        first.unlink()
        raise OSError("注入文件删除中途失败")

    monkeypatch.setattr(
        client.state_ref.index,
        "remove_entry_and_files",
        remove_one_file_then_fail,
    )
    failed = client.delete(
        f"/api/library/{media['id']}",
        params={"delete_files": "true"},
    )

    assert failed.status_code == 409
    assert "注入文件删除中途失败" in failed.text
    assert client.state_ref.database.one(
        "SELECT id FROM media WHERE id=?",
        (media["id"],),
    ) is not None
    assert client.state_ref.tag_store.tags_for_keys([media["source_key"]])[
        media["source_key"]
    ] == ["夯"]
    assert client.state_ref.deletion_store.for_keys([media["source_key"]]) == {}
    assert client.state_ref.index.get(media["source_key"]) is not None
    assert target.is_dir()

    monkeypatch.setattr(client.state_ref.index, "remove_entry_and_files", original)
    retried = client.delete(
        f"/api/library/{media['id']}",
        params={"delete_files": "true"},
    )
    assert retried.status_code == 200, retried.text
    assert client.state_ref.database.one(
        "SELECT id FROM media WHERE id=?",
        (media["id"],),
    ) is None


def test_database_failure_restores_retryable_index_and_rolls_back_other_stores(
    client,
    monkeypatch,
) -> None:
    media, target = _downloaded_media(client, "BVDBFAIL0001")
    client.state_ref.tag_store.set_tags(media["source_key"], ["夯"])
    original = client.state_ref.deletion_store.record

    def fail_record(*args, **kwargs):
        del args, kwargs
        raise sqlite3.OperationalError("注入删除记录提交失败")

    monkeypatch.setattr(client.state_ref.deletion_store, "record", fail_record)
    failed = client.delete(
        f"/api/library/{media['id']}",
        params={"delete_files": "true"},
    )

    assert failed.status_code == 409
    assert not target.exists()
    assert client.state_ref.database.one(
        "SELECT id FROM media WHERE id=?",
        (media["id"],),
    ) is not None
    assert client.state_ref.tag_store.tags_for_keys([media["source_key"]])[
        media["source_key"]
    ] == ["夯"]
    assert client.state_ref.deletion_store.for_keys([media["source_key"]]) == {}
    assert client.state_ref.index.get(media["source_key"]) is not None

    monkeypatch.setattr(client.state_ref.deletion_store, "record", original)
    retried = client.delete(
        f"/api/library/{media['id']}",
        params={"delete_files": "true"},
    )
    assert retried.status_code == 200, retried.text


def test_batch_delete_commits_each_item_and_reports_mixed_result(
    client,
    monkeypatch,
) -> None:
    failed_media, _ = _downloaded_media(client, "BVBATCHFAIL1")
    good_media, _ = _downloaded_media(client, "BVBATCHGOOD1")
    original = client.state_ref.index.remove_entry_and_files

    def fail_selected(key: str) -> bool:
        if key == failed_media["source_key"]:
            raise OSError("注入单项失败")
        return original(key)

    monkeypatch.setattr(
        client.state_ref.index,
        "remove_entry_and_files",
        fail_selected,
    )
    response = client.post(
        "/api/enhancements/library/delete",
        json={
            "media_ids": [failed_media["id"], good_media["id"], good_media["id"]],
            "delete_files": True,
        },
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["deleted"] == [good_media["id"]]
    assert failed_media["id"] in data["errors"]
    assert client.state_ref.database.one(
        "SELECT id FROM media WHERE id=?",
        (failed_media["id"],),
    ) is not None
    assert client.state_ref.database.one(
        "SELECT id FROM media WHERE id=?",
        (good_media["id"],),
    ) is None

    repeated = client.delete(
        f"/api/library/{good_media['id']}",
        params={"delete_files": "true"},
    )
    assert repeated.status_code == 404


@pytest.mark.parametrize("queued,delete_files", [(True, True), (False, False), (False, True)])
def test_delete_reimport_cannot_revive_old_copy(client, monkeypatch, queued, delete_files):
    from tests.test_v05_media import _join_copy, _submit

    media, target = _downloaded_media(client, "BVORIGINAL01")
    media_id, source = media["id"], media["primary_file_id"]
    catalog = client.state_ref.catalog_store
    entered, resume = threading.Event(), threading.Event()
    writes = []

    def encode(tool, original, work):
        writes.append(work)
        with work.open("wb") as output:
            output.write(b"partial")
            entered.set()
            assert resume.wait(8)

    monkeypatch.setattr(catalog, "_encode_copy", encode)
    if queued:
        catalog._transcode_lock.acquire()
    try:
        job = _submit(client, media_id, source)
        if not queued:
            assert entered.wait(5)
            assert not writes[0].is_relative_to(catalog.runtime.cache_dir / "compatible" / media_id)
        response = client.delete(f"/api/library/{media_id}", params={"delete_files": delete_files})
        assert response.status_code == 200 and target.exists() != delete_files
        assert catalog.transcode_status(job["id"])["status"] == "failed"
        created = client.post("/api/download", json={
            "bvids": [media["source_key"]], "force": True, "min_height": 0,
        })
        assert wait_terminal(client.state_ref.queue, created.json()["data"][0]["id"])["status"] == "success"
        assert catalog.media_detail(media_id, "alice")["files"][0]["id"] == source
    finally:
        resume.set()
        if queued:
            catalog._transcode_lock.release()
    assert _join_copy(client, job)["status"] == "failed"
    assert [f["kind"] for f in catalog.media_detail(media_id, "alice")["files"]] == ["media"]
    assert bool(writes) is not queued
    assert all(not work.exists() for work in writes)
