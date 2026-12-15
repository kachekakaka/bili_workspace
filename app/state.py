from __future__ import annotations

import os
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from app.bbdown import find_bbdown_exe, find_ffmpeg
from app.account_store import AuthStore
from app.catalog_store import CatalogStore
from app.config import ConfigStore
from app.cover_cache import CoverCache
from app.cookie import CookieChecker
from app.creator_imports import CreatorImportManager
from app.database import Database
from app.deletion_store import DeletionStore
from app.index_store import IndexStore
from app.integrity import IntegrityStatus, verify_tool_manifest
from app.library_service import LibraryService
from app.metadata import fetch_video_metadata
from app.paths import ROOT
from app.qr_login import QrLoginManager
from app.queue import TaskQueue
from app.runtime import RuntimeSettings
from app.tag_store import TagStore
from app.task_store import TaskStore
from app.userdata import UserdataIndexStore, migrate_legacy_database

_IN_MEMORY_TASK_HISTORY = 5000


def _label(path: Path | None) -> str:
    if path is None:
        return ""
    try:
        return path.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return path.name


@dataclass
class AppState:
    runtime: RuntimeSettings
    config_store: ConfigStore
    index: IndexStore
    queue: TaskQueue
    export_config_store: ConfigStore
    export_index: IndexStore
    export_queue: TaskQueue
    database: Database
    auth_store: AuthStore
    task_store: TaskStore
    catalog_store: CatalogStore
    tag_store: TagStore
    deletion_store: DeletionStore
    library_service: LibraryService
    cover_cache: CoverCache
    qr_login: QrLoginManager
    cookie_checker: CookieChecker
    creator_imports: CreatorImportManager
    tool_integrity: IntegrityStatus

    @classmethod
    def create(
        cls,
        *,
        config_path: Path | None = None,
        initial_config: dict | None = None,
        runner: Callable | None = None,
        cookie_checker: CookieChecker | None = None,
        metadata_fetcher: Callable | None = None,
    ) -> "AppState":
        runtime = RuntimeSettings.from_env()
        explicit_config_path = config_path is not None
        if config_path is None:
            config_path = runtime.config_dir / "config.json"

        startup_overrides: dict[str, object] = {}
        explicit_host = os.getenv("BILI_HOST", "").strip()
        explicit_port = os.getenv("BILI_PORT", "").strip()
        if explicit_host or runtime.launcher_managed:
            startup_overrides["host"] = runtime.host
        if explicit_port or runtime.launcher_managed:
            startup_overrides["port"] = runtime.port
        if runtime.server_mode or runtime.launcher_managed:
            startup_overrides.update(
                {
                    "download_dir": str(runtime.media_dir),
                    "bbdown_dir": str(runtime.bbdown_dir),
                }
            )
        store = ConfigStore(
            path=config_path,
            initial=initial_config,
            startup_overrides=startup_overrides,
            server_mode=runtime.server_mode,
        )
        cfg = store.get()

        # A non-loopback host in config automatically becomes authenticated
        # server mode, allowing phone/LAN access without an unsafe local bind.
        if store.server_mode and not runtime.server_mode and not runtime.launcher_managed:
            bind_host = cfg.host.strip().strip("[]").rstrip(".")
            trusted_hosts = runtime.trusted_hosts
            if (
                bind_host
                and bind_host not in {"0.0.0.0", "::"}
                and bind_host not in trusted_hosts
            ):
                trusted_hosts = (*trusted_hosts, bind_host)
            runtime = replace(
                runtime,
                mode="server",
                host=cfg.host,
                port=cfg.port,
                trusted_hosts=trusted_hosts,
                auth_required=True,
                allow_ip_hosts=True,
            )
        else:
            runtime = replace(runtime, host=cfg.host, port=cfg.port)

        # Tests and custom local configurations keep all V0.5 state beside their config.
        if explicit_config_path and not runtime.server_mode:
            base = Path(config_path).resolve().parent / ".v05_state"
            runtime = replace(
                runtime,
                config_dir=base,
                media_dir=cfg.download_path(),
                cache_dir=base / "cache",
                temp_dir=base / "tmp",
                database_path=base / "bili_workspace.db",
                auth_required=True,
                cookie_secure=False,
            )
            for directory in (
                runtime.config_dir,
                runtime.media_dir,
                runtime.cache_dir,
                runtime.temp_dir,
            ):
                directory.mkdir(parents=True, exist_ok=True)
        elif not runtime.server_mode and not runtime.launcher_managed:
            runtime = replace(runtime, media_dir=cfg.download_path())

        if runtime.mode in {"docker", "nas"}:
            migrate_legacy_database(runtime)
        userdata_root = runtime.database_path.parent.resolve()
        index_root = userdata_root / "indexes"

        integrity = verify_tool_manifest(cfg.bbdown_path())
        if integrity.checked and not integrity.ok:
            raise RuntimeError("工具完整性校验失败: " + "; ".join(integrity.errors))
        index = UserdataIndexStore(
            cfg.download_path(), index_root / "library.json"
        )
        fetcher = metadata_fetcher
        if fetcher is None and runner is None:
            fetcher = fetch_video_metadata

        export_root = (runtime.temp_dir / "exports").resolve()
        export_root.mkdir(parents=True, exist_ok=True)
        export_config = dict(store.as_dict())
        export_config["download_dir"] = str(export_root)
        export_config["default_group"] = "设备导出"
        export_store = ConfigStore(
            path=userdata_root / "export_runtime.json",
            initial=export_config,
            server_mode=runtime.server_mode,
            startup_overrides={
                "host": runtime.host,
                "port": runtime.port,
                "download_dir": str(export_root),
                "bbdown_dir": str(cfg.bbdown_path()),
            }
            if runtime.server_mode
            else None,
        )
        export_index = UserdataIndexStore(
            export_root, index_root / "exports.json"
        )

        database = Database(runtime)
        auth_store = AuthStore(database)
        tag_store = TagStore(database)
        deletion_store = DeletionStore(database)
        catalog_store = CatalogStore(database, index)
        task_store = TaskStore(database, export_index)
        task_store.recover_exports()
        task_store.cleanup_task_history()
        task_store.retry_index = catalog_store.retry_sync
        library_service = LibraryService(
            database,
            catalog_store,
            tag_store,
            deletion_store,
        )
        default_owner = auth_store.default_owner_user_id()
        download_slots = threading.Semaphore(runtime.download_concurrency)
        queue = TaskQueue(
            store,
            index,
            runner=runner,
            metadata_fetcher=fetcher,
            max_history=_IN_MEMORY_TASK_HISTORY,
            initial_tasks=task_store.load_task_snapshots("library"),
            on_state_change=lambda task_id, payload: task_store.persist_change(
                "library", task_id, payload
            ),
            execution_semaphore=download_slots,
            min_free_bytes=runtime.min_free_bytes,
            worker_count=runtime.download_concurrency,
            worker_name="library-worker",
            default_owner_user_id=default_owner,
            bbdown_data_dir=runtime.bbdown_credentials_dir,
        )

        export_queue = TaskQueue(
            export_store,
            export_index,
            runner=runner,
            metadata_fetcher=fetcher,
            max_history=_IN_MEMORY_TASK_HISTORY,
            initial_tasks=task_store.load_task_snapshots("device"),
            on_state_change=lambda task_id, payload: task_store.persist_change(
                "device", task_id, payload
            ),
            execution_semaphore=download_slots,
            min_free_bytes=runtime.min_free_bytes,
            worker_count=runtime.download_concurrency,
            worker_name="export-worker",
            default_owner_user_id=default_owner,
            namespace_by_owner=True,
            bbdown_data_dir=runtime.bbdown_credentials_dir,
        )

        task_store.on_repair = {"library": queue.notify_repaired, "device": export_queue.notify_repaired}
        checker = cookie_checker or CookieChecker(lambda: runtime.bbdown_credentials_dir)
        cover_cache = CoverCache(runtime.cache_dir / "covers")
        qr = QrLoginManager(lambda: runtime.bbdown_credentials_dir)

        def audit_creator_import(user_id: str, action: str, detail: str) -> None:
            auth_store.audit(
                user_id,
                action,
                detail,
                "",
                target_user_id=user_id,
            )

        creator_imports = CreatorImportManager(
            queue=queue,
            index=index,
            deletion_store=deletion_store,
            catalog_store=catalog_store,
            task_store=task_store,
            config_store=store,
            bbdown_dir=runtime.bbdown_credentials_dir,
            worker_window=runtime.download_concurrency,
            audit_callback=audit_creator_import,
        )
        return cls(
            runtime=runtime,
            config_store=store,
            index=index,
            queue=queue,
            export_config_store=export_store,
            export_index=export_index,
            export_queue=export_queue,
            database=database,
            auth_store=auth_store,
            task_store=task_store,
            catalog_store=catalog_store,
            tag_store=tag_store,
            deletion_store=deletion_store,
            library_service=library_service,
            cover_cache=cover_cache,
            qr_login=qr,
            cookie_checker=checker,
            creator_imports=creator_imports,
            tool_integrity=integrity,
        )

    def stop(self) -> None:
        self.creator_imports.stop()
        self.queue.stop()
        self.export_queue.stop()
        self.qr_login.stop()
        self.task_store.close()
        self.auth_store.close()
        self.database.close()

    def readiness(self) -> dict:
        cfg = self.config_store.get()
        bbdown_dir = cfg.bbdown_path()
        exe = find_bbdown_exe(bbdown_dir)
        ffmpeg = find_ffmpeg(bbdown_dir)
        return {
            "mode": self.runtime.mode,
            "server_mode": self.runtime.server_mode,
            "auth_required": self.runtime.auth_required,
            "public_base_url": self.runtime.public_base_url,
            "bbdown_ready": exe is not None,
            "bbdown_file": _label(exe) if exe else "未找到 BBDown 工具",
            "ffmpeg_ready": ffmpeg is not None,
            "ffmpeg_file": _label(ffmpeg),
            "download_dir": cfg.download_dir,
            "userdata_dir": str(self.runtime.database_path.parent),
            "database_path": str(self.runtime.database_path),
            "temp_dir": str(self.runtime.temp_dir),
            "cache_dir": str(self.runtime.cache_dir),
            "library": self.catalog_store.library_summary(),
            "tool_integrity": self.tool_integrity.to_dict(),
        }
