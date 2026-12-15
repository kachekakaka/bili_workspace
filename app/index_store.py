from __future__ import annotations

import json
import os
import shutil
import threading
import time
import warnings
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable
from weakref import WeakValueDictionary

from app.constants import MEDIA_EXTENSIONS
from app.io_utils import atomic_write_json
from app.path_safety import UnsafePathError, resolve_under

INDEX_NAME = ".bili_index.json"


class UnsafeIndexPathError(UnsafePathError):
    pass


class IndexStore:
    """Thread-safe download index with atomic writes and external-change detection."""

    def __init__(self, download_dir: Path):
        self._lock = threading.RLock()
        self._publication_locks: WeakValueDictionary[str, threading.RLock] = WeakValueDictionary()
        self.download_dir = Path()
        self.path = Path()
        self._data: dict[str, Any] = {}
        self._revision = 0
        self._known_stamp: tuple[int, int] | None = None
        self._unavailable = False
        self._fallback = False
        self._recover: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self.set_download_dir(download_dir)

    def publication_lock(self, key: str) -> threading.RLock:
        """Serialize publication and opening for one source or copy, not the entire catalog."""
        with self._lock:
            lock = self._publication_locks.get(key)
            if lock is None:
                lock = self._publication_locks[key] = threading.RLock()
            return lock

    def set_download_dir(self, download_dir: Path) -> None:
        with self._lock:
            resolved = Path(download_dir).resolve()
            if self.download_dir == resolved and self.path:
                return
            resolved.mkdir(parents=True, exist_ok=True)
            self.download_dir = resolved
            self.path = resolved / INDEX_NAME
            self._open_index()

    def _open_index(self) -> None:
        self._data = {}
        self._known_stamp = None
        self._fallback = False
        self._unavailable = True
        self._refresh_if_external_change()

    def set_recovery(self, recover: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Reconcile a missing/older snapshot before it can be used for writes."""
        with self._lock:
            self._recover = recover
            recovered = self._reconcile(self._data)
            if recovered is not self._data:
                self._data = recovered
                self._revision += 1

    def _reconcile(self, data: dict[str, Any]) -> dict[str, Any]:
        if not self._recover:
            return data
        if self._fallback:
            return self._recover({k: v for k, v in data.items() if isinstance(v, dict)})
        # A malformed value does not invalidate other entries or imply a deletion.
        broken = [key for key, value in data.items() if not isinstance(value, dict)]
        if not broken:
            return data
        restored = self._recover({})
        result = dict(data)
        for key in broken:
            if key in restored:
                result[key] = restored[key]
            else:
                result.pop(key)
        return result

    @property
    def unavailable(self) -> bool:
        return self._unavailable

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _refresh_if_external_change(self) -> None:
        try:
            stamp = self._file_stamp()
            if stamp == self._known_stamp and not self._unavailable:
                return
            data = self._load() if stamp is not None else None
            self._fallback = data is None
            if data is None:
                stamp = None
                backup = self.path.with_suffix(self.path.suffix + ".bak")
                try:
                    data = self._data or self._decode(backup)
                except (FileNotFoundError, ValueError):
                    data = {}
            data = self._reconcile(data)
        except OSError:
            # A missed read must be retried even if the file stamp never changes.
            self._unavailable = True
            return
        self._data = data
        self._known_stamp = stamp
        self._unavailable = False
        self._revision += 1

    @property
    def revision(self) -> int:
        with self._lock:
            self._refresh_if_external_change()
            return self._revision

    def change_token(self) -> tuple[str, int, int, int]:
        """Return a cheap token suitable for incremental media-library synchronization."""
        with self._lock:
            self._refresh_if_external_change()
            return self._change_token_locked()

    def _change_token_locked(self) -> tuple[str, int, int, int]:
        stamp = self._known_stamp or (0, 0)
        return str(self.path), self._revision, stamp[0], stamp[1]

    def snapshot_if_changed(
        self,
        previous_token: tuple[str, int, int, int] | None,
    ) -> tuple[
        tuple[str, int, int, int],
        int,
        dict[str, dict[str, Any]] | None,
    ]:
        """Atomically copy entries only when the caller's token is stale."""
        with self._lock:
            self._refresh_if_external_change()
            token = self._change_token_locked()
            count = len(self._data)
            if previous_token == token:
                return token, count, None
            return token, count, {
                str(key): deepcopy(value)
                for key, value in self._data.items()
                if isinstance(value, dict)
            }

    def snapshot(self) -> tuple[tuple[str, int, int, int], dict[str, dict[str, Any]]]:
        token, _count, entries = self.snapshot_if_changed(None)
        return token, entries or {}

    def _decode(self, path: Path) -> dict[str, Any]:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("索引顶层必须是 JSON 对象")
        return raw

    def _load(self) -> dict[str, Any] | None:
        try:
            return self._decode(self.path)
        except ValueError as primary_error:
            corrupt = self.path.with_name(f"{self.path.name}.corrupt-{time.time_ns()}")
            os.replace(self.path, corrupt)
            warnings.warn(
                f"索引损坏，已保留为 {corrupt.name}: {primary_error}",
                RuntimeWarning,
            )
            return None

    def _save(self) -> None:
        if self._unavailable:
            raise OSError("索引暂不可读，保留原文件")
        self.download_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.path, self._data, backup=True)
        self._fallback = False
        try:
            self._known_stamp = self._file_stamp()
        except OSError:
            # The replacement already committed. Do not roll back its media.
            self._unavailable = True
        self._revision += 1

    def _commit(self, changes: dict[str, dict[str, Any] | None]) -> None:
        previous = {key: self._data.get(key) for key in changes}
        for key, value in changes.items():
            if value is None:
                self._data.pop(key, None)
            else:
                self._data[key] = value
        try:
            self._save()
        except Exception:
            for key, value in previous.items():
                if value is None:
                    self._data.pop(key, None)
                else:
                    self._data[key] = value
            raise

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            self._refresh_if_external_change()
            value = self._data.get(key)
            return deepcopy(value) if isinstance(value, dict) else None

    def entries(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._refresh_if_external_change()
            return {
                str(key): deepcopy(value)
                for key, value in self._data.items()
                if isinstance(value, dict)
            }

    def _entry_target(self, entry: dict[str, Any]) -> Path | None:
        rel = str(entry.get("path") or "").strip()
        if not rel:
            return None
        try:
            return resolve_under(self.download_dir, rel)
        except UnsafePathError as exc:
            raise UnsafeIndexPathError(str(exc)) from exc

    def _entry_file(self, target: Path, rel: str) -> Path:
        try:
            candidate = resolve_under(self.download_dir, rel)
            if target.is_file():
                if candidate != target:
                    raise UnsafePathError("文件记录不属于索引目标")
            else:
                candidate.relative_to(target)
            return candidate
        except (UnsafePathError, ValueError) as exc:
            raise UnsafeIndexPathError(f"索引文件路径越出目标目录: {rel}") from exc

    def get_valid(self, key: str) -> dict[str, Any] | None:
        """Return an entry only when at least one recorded media output still exists."""
        with self._lock:
            self._refresh_if_external_change()
            if self._unavailable:
                raise OSError("索引暂不可读")
            entry = self._data.get(key)
            if not isinstance(entry, dict):
                return None
            target = self._entry_target(entry)
            if target is None or not target.exists():
                if not self.download_dir.is_dir():
                    raise OSError("媒体目录暂不可读")
                return None

            files = entry.get("files")
            if isinstance(files, list) and files:
                for item in files:
                    if not isinstance(item, dict):
                        continue
                    rel = str(item.get("path") or "").strip()
                    if not rel:
                        continue
                    candidate = self._entry_file(target, rel)
                    if candidate.is_file() and candidate.stat().st_size > 0:
                        return deepcopy(entry)
                return None

            candidates = [target] if target.is_file() else target.rglob("*")
            for candidate in candidates:
                if (
                    candidate.is_file()
                    and not candidate.is_symlink()
                    and candidate.suffix.lower() in MEDIA_EXTENSIONS
                    and candidate.stat().st_size > 0
                ):
                    return deepcopy(entry)
            return None

    def has(self, key: str) -> bool:
        return self.get_valid(key) is not None

    def list_groups(self) -> list[str]:
        with self._lock:
            self._refresh_if_external_change()
            groups = {
                str(entry.get("group") or "").strip()
                for entry in self._data.values()
                if isinstance(entry, dict) and str(entry.get("group") or "").strip()
            }
        return sorted(groups, key=lambda item: item.casefold())

    def put(
        self,
        key: str,
        *,
        title: str = "",
        path: str,
        files: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._refresh_if_external_change()
            target = resolve_under(self.download_dir, path)
            for item in files:
                self._entry_file(target, str(item.get("path") or ""))
            entry: dict[str, Any] = {
                "title": title,
                "path": path,
                "files": deepcopy(files),
                "finished_at": time.time(),
            }
            if extra:
                entry.update(deepcopy(extra))
            self._commit({key: entry})

    def patch_entry(self, key: str, patch: dict[str, Any]) -> bool:
        return self.patch_entries({key: patch}) > 0

    def patch_entries(self, patches: dict[str, dict[str, Any]]) -> int:
        """Batch metadata updates into one atomic index write."""
        with self._lock:
            self._refresh_if_external_change()
            changed: dict[str, dict[str, Any] | None] = {}
            for key, values in patches.items():
                entry = self._data.get(key)
                if not isinstance(entry, dict) or not isinstance(values, dict):
                    continue
                updated = deepcopy(entry)
                for field, value in values.items():
                    if value is None:
                        updated.pop(str(field), None)
                    else:
                        updated[str(field)] = deepcopy(value)
                if updated != entry:
                    changed[key] = updated
            if changed:
                self._commit(changed)
            return len(changed)

    def discard_entry(self, key: str, *, expected_path: str | None = None) -> bool:
        """Remove index metadata only; never touches files."""
        with self._lock:
            self._refresh_if_external_change()
            if self._unavailable:
                raise OSError("索引暂不可读")
            entry = self._data.get(key)
            if not isinstance(entry, dict) or (expected_path is not None and entry.get("path") != expected_path):
                return False
            self._commit({key: None})
            return True

    def restore_entry(self, key: str, entry: dict[str, Any]) -> None:
        """Restore one previously captured entry after a later commit failed."""
        if not isinstance(entry, dict):
            raise ValueError("索引恢复条目必须是对象")
        with self._lock:
            self._refresh_if_external_change()
            restored = deepcopy(entry)
            target = self._entry_target(restored)
            if target is None:
                raise UnsafeIndexPathError("索引恢复条目缺少目标路径")
            files = restored.get("files") or []
            if not isinstance(files, list):
                raise UnsafeIndexPathError("索引恢复条目的文件列表无效")
            for item in files:
                if not isinstance(item, dict):
                    raise UnsafeIndexPathError("索引恢复条目的文件记录无效")
                rel = str(item.get("path") or "").strip()
                if rel:
                    self._entry_file(target, rel)
            self._commit({str(key): restored})

    def remove_entry_and_files(self, key: str) -> bool:
        """Delete a recorded target only after strict download-root containment checks."""
        with self._lock:
            self._refresh_if_external_change()
            if self._unavailable:
                raise OSError("索引暂不可读")
            entry = self._data.get(key)
            if not isinstance(entry, dict):
                return False
            target = self._entry_target(entry)
            if target is not None and target.exists():
                if target.is_symlink():
                    raise UnsafeIndexPathError(f"拒绝删除符号链接: {target}")
                if target.is_dir():
                    shutil.rmtree(target)
                elif target.is_file():
                    target.unlink()
                else:
                    raise UnsafeIndexPathError(f"拒绝删除特殊文件: {target}")
            self._commit({key: None})
            return True
