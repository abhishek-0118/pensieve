"""File watcher for incremental re-indexing using watchdog."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from ..config import WorkspaceConfig, should_ignore_path, SUPPORTED_EXTENSIONS

logger = logging.getLogger("pensieve.watcher")


class _IndexHandler(FileSystemEventHandler):
    def __init__(
        self, workspace: WorkspaceConfig,
        on_change: Callable[[Path], None],
        on_delete: Callable[[Path], None],
    ):
        self._workspace = workspace
        self._on_change = on_change
        self._on_delete = on_delete
        self._debounce: dict[str, float] = {}
        self._debounce_seconds = 1.0

    def _should_process(self, path: Path) -> bool:
        if path.suffix not in SUPPORTED_EXTENSIONS:
            return False
        return not should_ignore_path(path, self._workspace)

    def _debounced(self, path_str: str) -> bool:
        now = time.time()
        last = self._debounce.get(path_str, 0)
        if now - last < self._debounce_seconds:
            return False
        self._debounce[path_str] = now
        return True

    def on_created(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        path = Path(str(event.src_path))
        if self._should_process(path) and self._debounced(str(path)):
            logger.info("File created: %s", path)
            self._on_change(path)

    def on_modified(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        path = Path(str(event.src_path))
        if self._should_process(path) and self._debounced(str(path)):
            logger.info("File modified: %s", path)
            self._on_change(path)

    def on_deleted(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        path = Path(str(event.src_path))
        if self._should_process(path):
            logger.info("File deleted: %s", path)
            self._on_delete(path)


class FileWatcher:
    def __init__(
        self, workspace: WorkspaceConfig,
        on_change: Callable[[Path], None],
        on_delete: Callable[[Path], None],
    ):
        self._workspace = workspace
        self._observer = Observer()
        self._handler = _IndexHandler(workspace, on_change, on_delete)

    def start(self) -> None:
        self._observer.schedule(
            self._handler, str(self._workspace.root), recursive=True)
        self._observer.start()
        logger.info("Watching %s for changes", self._workspace.root)

    def stop(self) -> None:
        self._observer.stop()
        self._observer.join()
        logger.info("Stopped watching %s", self._workspace.root)

    def is_alive(self) -> bool:
        return self._observer.is_alive()
