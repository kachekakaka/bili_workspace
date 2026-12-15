import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import ConfigStore
from app.index_store import IndexStore
from app.progress import PHASE_LABELS, ProgressEvent
from app.queue import Task, TaskQueue
import app.queue as queue_module
from app.task_logs import task_log_path
from app.urls import Target
from tests.conftest import wait_terminal


@pytest.mark.parametrize("failure", ["cleanup", "persist", "none"])
def test_retry_prepares_before_publication_and_preserves_terminal_on_error(tmp_env, monkeypatch, failure):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    release = threading.Event()
    started = threading.Event()

    def runner(argv, **kwargs):
        started.set()
        assert release.wait(5)
        return SimpleNamespace(returncode=1, stdout="", stderr="synthetic failure")

    queue = TaskQueue(store, index, runner=runner, metadata_fetcher=None,
                      initial_tasks=[Task(id="retry-owned", key="K", url="https://example.invalid", bvid=None,
                                          force=False, status="failed", error="original").to_dict()])
    original = queue_module.cleanup_work_dir
    observed = []

    def cleanup(*args):
        if threading.current_thread() is not threading.main_thread():
            return original(*args)
        observed.append(queue.get_task("retry-owned")["status"])
        assert not started.is_set()
        if failure == "cleanup":
            raise PermissionError("synthetic busy directory")
        return original(*args)

    def persist(payload):
        assert queue.get_task("retry-owned")["status"] == "failed"
        assert payload["status"] == "queued"
        if failure == "persist":
            raise ValueError("synthetic persistence failure")

    monkeypatch.setattr(queue_module, "cleanup_work_dir", cleanup)
    try:
        if failure != "none":
            with pytest.raises(ValueError):
                queue.retry("retry-owned", before_publish=persist)
            assert queue.get_task("retry-owned")["error"] == "original"
            assert queue.active_count() == 0
            assert not started.is_set()
        else:
            queue.retry("retry-owned", before_publish=persist)
            assert started.wait(5)
            with pytest.raises(ValueError, match="尚未结束"):
                queue.retry("retry-owned")
        assert observed == ["failed"]
    finally:
        release.set()
        queue.stop()


def test_retry_drains_previous_terminal_notification_before_durable_reset(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    release = threading.Event()
    persisted = []

    def runner(argv, **kwargs):
        assert release.wait(5)
        return SimpleNamespace(returncode=1, stdout="", stderr="synthetic failure")

    queue = TaskQueue(store, index, runner=runner, metadata_fetcher=None,
                      initial_tasks=[Task(id="retry-notify", key="K", url="https://example.invalid", bvid=None,
                                          force=False, status="failed").to_dict()])
    queue.on_state_change = lambda task_id, payload: persisted.append(payload["status"])
    try:
        # A finishing worker has made the terminal state visible but has not yet
        # flushed its notification; a retry can arrive in this exact interval.
        with queue._lock:
            queue._notify_locked(queue._tasks["retry-notify"])
        queue.retry("retry-notify", before_publish=lambda payload: persisted.append("durable-reset"))
        assert persisted.index("failed") < persisted.index("durable-reset")
    finally:
        release.set()
        queue.stop()


def _target(i: int) -> Target:
    key = f"K{i:03d}"
    return Target(key=key, url=f"https://www.bilibili.com/video/BV{i:010d}")


def test_serial_success_and_real_artifact_index(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    calls = []

    def runner(argv, **kwargs):
        del kwargs
        calls.append(argv)
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "demo.mp4").write_bytes(b"video")
        time.sleep(0.02)
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    queue = TaskQueue(store, index, runner=runner)
    created = queue.enqueue([_target(1), _target(2)])
    for task in created:
        assert wait_terminal(queue, task["id"])["status"] == "success"
    assert len(calls) == 2
    assert index.has("K001") and index.has("K002")
    queue.stop()


def test_zero_exit_without_media_is_failed(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    queue = TaskQueue(
        store,
        index,
        runner=lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="ok", stderr=""),
    )
    created = queue.enqueue([_target(3)])[0]
    task = wait_terminal(queue, created["id"])
    assert task["status"] == "failed"
    assert "未生成" in task["error"]
    assert index.get("K003") is None
    queue.stop()


def test_force_replaces_only_after_new_artifact_is_valid(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    contents = iter((b"first", b"second"))

    def runner(argv, **kwargs):
        del kwargs
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "demo.mp4").write_bytes(next(contents))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner)
    first = queue.enqueue([_target(4)])[0]
    assert wait_terminal(queue, first["id"])["status"] == "success"
    final = tmp_env.download_dir / "groups" / "未分组" / "items" / "K004" / "demo.mp4"
    assert final.read_bytes() == b"first"
    forced = queue.enqueue([_target(4)], force=True)[0]
    assert wait_terminal(queue, forced["id"])["status"] == "success"
    assert final.read_bytes() == b"second"
    queue.stop()


def test_failed_force_keeps_old_file_and_index(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    calls = 0

    def runner(argv, **kwargs):
        nonlocal calls
        del kwargs
        calls += 1
        work = Path(argv[argv.index("--work-dir") + 1])
        if calls == 1:
            (work / "demo.mp4").write_bytes(b"old")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner)
    first = queue.enqueue([_target(5)])[0]
    assert wait_terminal(queue, first["id"])["status"] == "success"
    forced = queue.enqueue([_target(5)], force=True)[0]
    assert wait_terminal(queue, forced["id"])["status"] == "failed"
    final = tmp_env.download_dir / "groups" / "未分组" / "items" / "K005" / "demo.mp4"
    assert final.read_bytes() == b"old"
    assert index.has("K005")
    queue.stop()


def test_history_limit_never_drops_queued_tasks(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    release = threading.Event()
    started = threading.Event()
    calls = []

    def runner(argv, **kwargs):
        del kwargs
        calls.append(argv)
        started.set()
        release.wait(timeout=5)
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "demo.mp4").write_bytes(b"x")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner, max_history=3, max_pending=10)
    try:
        created = queue.enqueue([_target(i) for i in range(5)])
        assert len(created) == 5
        assert started.wait(timeout=2)
        assert len(queue.list_tasks()) == 5
        assert all(queue.get_task(task["id"]) is not None for task in created)
        release.set()
        assert wait_terminal(queue, created[-1]["id"], timeout=60)["status"] == "success"
        assert len(calls) == 5
        assert len(queue.list_tasks()) <= 3
        assert queue.get_task(created[-1]["id"]) is not None
    finally:
        release.set()
        queue.stop()


def test_cancel_queued_task(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    release = threading.Event()

    def runner(argv, **kwargs):
        del kwargs
        release.wait(timeout=3)
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "demo.mp4").write_bytes(b"x")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner)
    first, second = queue.enqueue([_target(200), _target(201)])
    deadline = time.time() + 2
    while time.time() < deadline:
        if queue.get_task(first["id"])["status"] == "running":
            break
        time.sleep(0.01)
    assert queue.cancel(second["id"]) is True
    assert queue.get_task(second["id"])["status"] == "cancelled"
    release.set()
    queue.stop()


def test_progress_and_phase_changes_notify_only_when_visible_state_changes(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    seen = []
    queue = TaskQueue(store, index, on_state_change=lambda *args: seen.append(args))
    task = Task(
        id="progress-notify",
        key="KPROGRESS",
        url="https://www.bilibili.com/video/BV1PROGRESS1",
        bvid="BV1PROGRESS1",
        force=False,
        status="running",
        phase="resolving",
        phase_label=PHASE_LABELS["resolving"],
    )
    event = ProgressEvent(
        phase="download_video",
        phase_label=PHASE_LABELS["download_video"],
        progress_percent=12.5,
        speed_text="1 MiB/s",
        message="下载视频 12.5%",
    )
    try:
        before = queue.change_count()
        queue._set_progress(task, event)
        assert queue.change_count() == before + 1
        assert len(seen) == 1

        queue._set_progress(task, event)
        assert queue.change_count() == before + 1
        assert len(seen) == 1

        queue._set_phase(task, "merge", message="正在混流", percent=None)
        assert queue.change_count() == before + 2
        queue._set_phase(task, "merge", message="正在混流", percent=None)
        assert queue.change_count() == before + 2

        task.phase = "cancelling"
        queue._set_progress(task, event)
        assert task.phase == "cancelling"
        assert queue.change_count() == before + 2
    finally:
        queue.stop()


def test_change_count_is_published_after_state_callback(tmp_env, monkeypatch):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    order = []
    queue = TaskQueue(
        store,
        index,
        on_state_change=lambda *_args: order.append("persisted"),
    )
    original_bump = queue._bump_change_locked

    def ordered_bump():
        order.append("published")
        original_bump()

    monkeypatch.setattr(queue, "_bump_change_locked", ordered_bump)
    task = Task(
        id="notification-order",
        key="KORDER",
        url="https://www.bilibili.com/video/BV1ORDER001",
        bvid="BV1ORDER001",
        force=False,
    )
    try:
        with queue._lock:
            queue._notify_locked(task)
        queue._flush_notifications()
        assert order == ["persisted", "published"]
    finally:
        queue.stop()


def test_state_callback_runs_without_holding_queue_lock(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    callback_can_read = threading.Event()
    queue = None

    def persist(_task_id, _payload):
        assert queue is not None
        reader = threading.Thread(
            target=lambda: (queue.list_tasks(), callback_can_read.set()),
            daemon=True,
        )
        reader.start()
        reader.join(timeout=1)
        assert not reader.is_alive()

    queue = TaskQueue(store, index, on_state_change=persist)
    try:
        queue.enqueue([_target(207)])
        assert callback_can_read.is_set()
    finally:
        queue.stop()


def test_in_place_retry_preserves_identity_owner_and_created_at(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    second_started = threading.Event()
    release_second = threading.Event()
    calls = 0

    def runner(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            second_started.set()
            release_second.wait(timeout=5)
        return SimpleNamespace(returncode=1, stdout="", stderr="模拟失败")

    queue = TaskQueue(
        store,
        index,
        runner=runner,
        default_owner_user_id="owner-default",
    )
    try:
        created = queue.enqueue([_target(208)], owner_user_id="owner-a")[0]
        failed = wait_terminal(queue, created["id"])
        assert failed["status"] == "failed"

        retried = queue.retry(created["id"])
        assert retried["id"] == created["id"]
        assert retried["owner_user_id"] == "owner-a"
        assert retried["created_at"] == created["created_at"]
        assert second_started.wait(timeout=2)
        log = queue.get_log(created["id"], tail_chars=None)
        assert "原地重试" in str(log["text"])
        release_second.set()
        assert wait_terminal(queue, created["id"])["status"] == "failed"
    finally:
        release_second.set()
        queue.stop()


@pytest.mark.parametrize(
    ("case", "status", "phase"),
    [
        ("success", "success", "success"),
        ("skipped", "skipped", "skipped"),
        ("failed", "failed", "failed"),
        ("cancelled", "cancelled", "cancelled"),
        ("paused", "cancelled", "paused"),
    ],
)
def test_every_terminal_task_variant_can_retry_in_place(
    tmp_env,
    case: str,
    status: str,
    phase: str,
):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    task_id = f"retry-{case}"
    source_key = f"SOURCE-{case}"

    def runner(*_args, **_kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="模拟重试失败")

    queue = TaskQueue(
        store,
        index,
        runner=runner,
        initial_tasks=[
            {
                "id": task_id,
                "key": source_key,
                "source_key": source_key,
                "url": f"https://example.invalid/{case}",
                "bvid": None,
                "force": False,
                "owner_user_id": "owner-a",
                "status": status,
                "phase": phase,
                "created_at": 123.0,
                "finished_at": 456.0,
                "retry_of": "obsolete-attempt",
                "log_tail": "旧执行日志",
                "log_size": 18,
            }
        ],
        default_owner_user_id="owner-default",
    )
    try:
        retried = queue.retry(task_id)
        assert retried["id"] == task_id
        assert retried["owner_user_id"] == "owner-a"
        assert retried["created_at"] == 123.0
        assert retried["retry_of"] == ""
        assert retried["status"] == "queued"
        assert retried["log_tail"] == ""
        assert retried["files"] == []
        assert retried["output_path"] == ""
    finally:
        queue.stop()


def test_pause_can_be_upgraded_to_cancel_without_false_terminal_state(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    started = threading.Event()
    release = threading.Event()

    def runner(argv, **kwargs):
        del kwargs
        started.set()
        release.wait(timeout=5)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner)
    try:
        created = queue.enqueue([_target(202)])[0]
        assert started.wait(timeout=2)

        pausing = queue.pause(created["id"])
        assert pausing["status"] == "running"
        assert pausing["phase"] == "pausing"
        assert pausing["finished_at"] is None

        cancelling = queue.cancel_task(created["id"])
        assert cancelling["status"] == "running"
        assert cancelling["phase"] == "cancelling"
        assert cancelling["finished_at"] is None
        assert queue.cancel_task(created["id"])["phase"] == "cancelling"

        release.set()
        finished = wait_terminal(queue, created["id"])
        assert finished["status"] == "cancelled"
        assert finished["phase"] == "cancelled"
        assert finished["finished_at"] is not None
        assert queue.cancel_task(created["id"])["phase"] == "cancelled"
    finally:
        release.set()
        queue.stop()


def test_cancel_during_synchronous_metadata_wait_does_not_start_preflight(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    metadata_started = threading.Event()
    release = threading.Event()
    runner_calls = []

    def metadata_fetcher(*_args):
        metadata_started.set()
        release.wait(timeout=5)
        return {"title": "延迟元数据"}

    def runner(argv, **kwargs):
        del kwargs
        runner_calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(
        store,
        index,
        runner=runner,
        metadata_fetcher=metadata_fetcher,
    )
    try:
        created = queue.enqueue([_target(205)])[0]
        assert metadata_started.wait(timeout=2)
        cancelling = queue.cancel_task(created["id"])
        assert cancelling["status"] == "running"
        assert cancelling["phase"] == "cancelling"
        assert cancelling["finished_at"] is None
        release.set()
        finished = wait_terminal(queue, created["id"])
        assert finished["phase"] == "cancelled"
        assert runner_calls == []
    finally:
        release.set()
        queue.stop()


def test_cancel_while_execution_slot_arrives_commits_terminal_once(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    entered = threading.Event()
    allow_acquire = threading.Event()
    seen = []
    terminal_persisted = threading.Event()

    def persist(_task_id, payload):
        seen.append(payload)
        if payload and payload["status"] == "cancelled":
            terminal_persisted.set()

    class GateSemaphore:
        def acquire(self, timeout):
            del timeout
            entered.set()
            allow_acquire.wait(timeout=3)
            return True

        def release(self):
            return None

    queue = TaskQueue(
        store,
        index,
        runner=lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0, stdout="", stderr=""
        ),
        execution_semaphore=GateSemaphore(),
        on_state_change=persist,
    )
    try:
        created = queue.enqueue([_target(206)])[0]
        assert entered.wait(timeout=2)
        cancelling = queue.cancel_task(created["id"])
        assert cancelling["phase"] == "cancelling"
        allow_acquire.set()
        finished = wait_terminal(queue, created["id"])
        assert finished["phase"] == "cancelled"
        assert terminal_persisted.wait(timeout=2)
        terminal = [
            payload
            for payload in seen
            if payload
            and payload["id"] == created["id"]
            and payload["status"] == "cancelled"
        ]
        assert len(terminal) == 1
    finally:
        allow_acquire.set()
        queue.stop()


def test_queued_pause_is_terminal_and_cannot_be_relabelled_as_cancel(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    started = threading.Event()
    release = threading.Event()

    def runner(argv, **kwargs):
        del kwargs
        started.set()
        release.wait(timeout=5)
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "demo.mp4").write_bytes(b"x")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner)
    try:
        _running, queued = queue.enqueue([_target(203), _target(204)])
        assert started.wait(timeout=2)
        paused = queue.pause(queued["id"])
        assert paused["status"] == "cancelled"
        assert paused["phase"] == "paused"
        assert paused["finished_at"] is not None
        assert queue.pause(queued["id"])["phase"] == "paused"
        with pytest.raises(ValueError, match="已暂停"):
            queue.cancel_task(queued["id"])
    finally:
        release.set()
        queue.stop()


def test_import_window_and_manual_reserve_are_checked_at_publication(tmp_env, monkeypatch):
    from tests.test_creator_imports import _manager, _start, _video, _wait_for

    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    release = threading.Event()
    def runner(*args, **kwargs):
        release.wait(10)
        return SimpleNamespace(returncode=1, stdout="", stderr="synthetic")

    queue = TaskQueue(store, index, runner=runner, metadata_fetcher=None, max_pending=100)
    manager = _manager(queue, lambda *_: {"total": 1, "pages": 1, "items": [_video(501, 190)]},
                       worker_window=1)
    full = threading.Event()
    original = queue.enqueue

    def submit(*args, **kwargs):
        if not full.is_set():
            original([_target(499)])
            try:
                return original(*args, **kwargs)
            except queue_module.QueueFullError:
                full.set()
                raise
        return original(*args, **kwargs)

    try:
        tasks = queue.enqueue([_target(i) for i in range(1, 99)])
        monkeypatch.setattr(queue, "enqueue", submit)
        job_id = _start(manager)
        assert full.wait(5)
        assert not manager.task_store.registered
        assert queue.active_count() == 99
        queue.cancel(tasks[-1]["id"])
        result = _wait_for(manager, job_id, {"completed"})
        assert result["queued"] == 1 and result["failed_count"] == 0
        assert queue.active_count() == 99
        assert len(manager.task_store.registered) == 1
        original([_target(502)])
        assert queue.active_count() == 100
    finally:
        manager.stop()
        release.set()
        queue.stop()


@pytest.mark.parametrize("history_size", [0, 500])
def test_import_reads_only_active_window_without_building_task_cards(tmp_env, monkeypatch, history_size):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    history = [Task(id=f"old-{i}", key=str(i), url="test", bvid=None, force=False,
                    status="success").to_dict() for i in range(history_size)]
    queue = TaskQueue(store, IndexStore(tmp_env.download_dir), initial_tasks=history, max_history=1000)

    class ActiveReads(dict):
        def __getitem__(self, key):
            assert key == active
            return super().__getitem__(key)

        def values(self):
            pytest.fail("scanned historical tasks")

        items = __iter__ = values

    try:
        with queue._cv:
            active = queue.enqueue([_target(80)])[0]["id"]
            with monkeypatch.context() as patch:
                patch.setattr(queue, "_tasks", ActiveReads(queue._tasks))
                patch.setattr(queue, "_queue_positions_locked", lambda: pytest.fail("ranking"))
                patch.setattr(Task, "to_dict", lambda *_a, **_kw: pytest.fail("serialization"))
                assert queue.has_active_key(_target(80).key)
                assert not queue.has_active_key("absent")
                assert queue.import_capacity({active, "old-1", "evicted"}) == ({active}, queue.max_pending - 1)
            queue.cancel(active)
            assert queue.import_capacity({active}) == (set(), queue.max_pending)
    finally:
        queue.stop()


def test_unavailable_item_yields_to_other_work_and_recovers(tmp_env, monkeypatch):
    from tests.conftest import artifact_runner

    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    original = index.get_valid
    target = _target(80)
    available = threading.Event()
    def read(key):
        if key == target.key and not available.is_set():
            raise OSError("offline")
        return original(key)

    monkeypatch.setattr(index, "get_valid", read)
    queue = TaskQueue(store, index, runner=artifact_runner(), metadata_fetcher=None)
    try:
        with pytest.raises(queue_module.BatchConflictError) as conflict:
            queue.enqueue([target, _target(81)], strict=True)
        assert [item["code"] for item in conflict.value.reasons] == ["index_unavailable"]
        assert not queue.list_tasks()
        first, second = queue.enqueue([target, _target(81)])
        assert wait_terminal(queue, second["id"])["status"] == "success"
        assert queue.get_task(first["id"])["status"] == "queued"
        available.set()
        with queue._cv:
            queue._deferred[first["id"]] = 0
            queue._cv.notify_all()
        assert wait_terminal(queue, first["id"])["status"] == "success"
    finally:
        queue.stop()


def test_non_forced_download_keeps_media_that_reappears_before_publication(tmp_env, monkeypatch):
    from tests.conftest import artifact_runner

    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    promote = queue_module.promote_work_dir
    def restore_before_commit(root, key, task_id, **kwargs):
        directory = root / kwargs["final_rel"]
        directory.mkdir(parents=True)
        (directory / "old.mp4").write_bytes(b"keep")
        index.put(key, path=kwargs["final_rel"], files=[{"path": kwargs["final_rel"] + "/old.mp4"}])
        return promote(root, key, task_id, **kwargs)

    monkeypatch.setattr(queue_module, "promote_work_dir", restore_before_commit)
    queue = TaskQueue(store, index, runner=artifact_runner(), metadata_fetcher=None)
    try:
        task = queue.enqueue([_target(82)])[0]
        assert wait_terminal(queue, task["id"])["status"] == "skipped"
        indexed = index.get_valid(task["key"])
        assert (tmp_env.download_dir / indexed["path"] / "old.mp4").read_bytes() == b"keep"
    finally:
        queue.stop()


def test_in_place_retry_keeps_media_replaced_during_download(tmp_env, monkeypatch):
    from tests.conftest import artifact_runner

    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    queue = TaskQueue(store, index, runner=artifact_runner(), metadata_fetcher=None)
    try:
        task_id = queue.enqueue([_target(83)])[0]["id"]
        completed = wait_terminal(queue, task_id)
        assert completed["status"] == "success"
        original = tmp_env.download_dir / completed["files"][0]["path"]
        promote = queue_module.promote_work_dir

        def change_before_commit(*args, **kwargs):
            original.write_bytes(b"new content")
            return promote(*args, **kwargs)

        monkeypatch.setattr(queue_module, "promote_work_dir", change_before_commit)
        queue.retry(task_id)
        assert wait_terminal(queue, task_id)["status"] == "skipped"
        assert original.read_bytes() == b"new content"
    finally:
        queue.stop()


def test_force_rolls_back_old_output_when_index_commit_fails(tmp_env):
    from app.config import ConfigStore
    from app.index_store import IndexStore

    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    old_dir = tmp_env.download_dir / "items" / "BVROLLBACK01"
    old_dir.mkdir(parents=True)
    old_file = old_dir / "old.mp4"
    old_file.write_bytes(b"old")
    stat = old_file.stat()
    index.put(
        "BVROLLBACK01",
        title="old",
        path="items/BVROLLBACK01",
        files=[{
            "path": "items/BVROLLBACK01/old.mp4",
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }],
    )

    original_put = index.put

    def fail_put(*args, **kwargs):
        del args, kwargs
        raise OSError("simulated index failure")

    index.put = fail_put  # type: ignore[method-assign]

    def runner(argv, **kwargs):
        del kwargs
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "new.mp4").write_bytes(b"new")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner)
    try:
        task = queue.enqueue(
            [Target(key="BVROLLBACK01", url="https://www.bilibili.com/video/BVROLLBACK01")],
            force=True,
        )[0]
        done = wait_terminal(queue, task["id"])
        assert done["status"] == "failed"
        assert old_file.read_bytes() == b"old"
        assert not (old_dir / "new.mp4").exists()
    finally:
        index.put = original_put  # type: ignore[method-assign]
        queue.stop()


def test_clear_finished_removes_task_log_but_keeps_media(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)

    def runner(argv, **kwargs):
        del kwargs
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "demo.mp4").write_bytes(b"media")
        return SimpleNamespace(returncode=0, stdout="finished", stderr="")

    queue = TaskQueue(store, index, runner=runner)
    created = queue.enqueue([_target(301)])[0]
    done = wait_terminal(queue, created["id"])
    log_path = task_log_path(tmp_env.download_dir, created["id"])
    output = tmp_env.download_dir / done["output_path"] / "demo.mp4"
    assert log_path.is_file()
    assert output.is_file()
    assert queue.clear_finished() == 1
    assert queue.get_task(created["id"]) is None
    assert not log_path.exists()
    assert output.read_bytes() == b"media"
    queue.stop()


def test_newly_finished_task_is_retained_when_history_is_trimmed(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    release = threading.Event()
    started = threading.Event()

    def runner(argv, **kwargs):
        del kwargs
        started.set()
        release.wait(timeout=3)
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "demo.mp4").write_bytes(b"x")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner, max_history=3, max_pending=10)
    running = queue.enqueue([_target(310)])[0]
    assert started.wait(timeout=2)
    # Duplicate submissions create terminal skipped records while the first task is active.
    for _ in range(4):
        queue.enqueue([_target(310)])
    release.set()
    done = wait_terminal(queue, running["id"])
    assert done["status"] == "success"
    assert queue.get_task(running["id"]) is not None
    assert len(queue.list_tasks()) <= 3
    queue.stop()

def test_change_count_increments_without_persistence_callback(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)

    def runner(argv, **kwargs):
        del kwargs
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "demo.mp4").write_bytes(b"video")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner)
    before = queue.change_count()
    created = queue.enqueue([_target(401)])
    assert queue.change_count() > before
    task = wait_terminal(queue, created[0]["id"])
    assert task["status"] == "success"
    assert queue.change_count() > before
    queue.stop()


def test_change_count_increments_with_callback(tmp_env):
    store = ConfigStore(path=tmp_env.config_path, initial=tmp_env.initial)
    index = IndexStore(tmp_env.download_dir)
    seen = []

    def runner(argv, **kwargs):
        del kwargs
        work = Path(argv[argv.index("--work-dir") + 1])
        (work / "demo.mp4").write_bytes(b"video")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    queue = TaskQueue(store, index, runner=runner, on_state_change=lambda *args: seen.append(args))
    before = queue.change_count()
    queue.enqueue([_target(402)])
    wait_terminal(queue, queue.list_tasks()[0]["id"])
    assert queue.change_count() > before
    assert seen
    queue.stop()


@pytest.mark.parametrize("replace", ["force", "retry", "rollback"])
def test_original_publication_coordinates_with_compatible_copy(client, monkeypatch, replace):
    from tests.test_v05_media import _download_one, _join_copy, _submit

    state = client.state_ref
    first = _download_one(client)
    item = client.get("/api/library").json()["data"]["items"][0]
    ready, swapped, publishing = threading.Event(), threading.Event(), threading.Event()
    put = state.index.put
    publish = state.catalog_store._publish_copy

    def encode(tool, source, output):
        output.write_bytes(b"from original")
        ready.set()
        assert swapped.wait(5)

    def publish_copy(*args):
        publishing.set()
        return publish(*args)

    def save_index(*args, **kwargs):
        swapped.set()
        assert publishing.wait(5)
        if replace == "rollback":
            raise OSError("index unavailable")
        return put(*args, **kwargs)

    monkeypatch.setattr(state.catalog_store, "_encode_copy", encode)
    monkeypatch.setattr(state.catalog_store, "_publish_copy", publish_copy)
    monkeypatch.setattr(state.index, "put", save_index)
    job = _submit(client, item["id"], item["primary_file_id"])
    assert ready.wait(5)
    if replace == "retry":
        state.queue.retry(first["id"])
        task_id = first["id"]
    else:
        request = client.post("/api/download", json={
            "items": [{"bvid": first["bvid"], "title": first["title"]}],
            "group": "媒体测试", "min_height": 1080, "force": True,
        })
        task_id = request.json()["data"][0]["id"]
    result = wait_terminal(state.queue, task_id)
    assert swapped.is_set() and publishing.is_set()
    assert result["status"] == ("failed" if replace == "rollback" else "success")
    done = _join_copy(client, job)
    assert done["status"] == ("success" if replace == "rollback" else "failed")
    files = state.catalog_store.media_detail(item["id"], "local")["files"]
    assert any(f["kind"] == "compatible" for f in files) == (replace == "rollback")
