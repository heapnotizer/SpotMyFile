"""Indexing orchestrator encapsulating writer locking, DB bootstrap, discovery, and sync."""

import fcntl

from spotmyfile.config import Settings
from spotmyfile.db import DB_FILENAME, FileRegistry, SQLiteDatabase
from spotmyfile.discovery import Discovery
from spotmyfile.syncer import Syncer, SyncSummary

LOCK_FILENAME = "index.lock"


class IndexLockError(Exception):
    """Raised when another indexing process already holds the writer lock."""


class Indexer:
    """Runs the single-writer indexing pipeline independently of the CLI."""

    def __init__(self, settings: Settings) -> None:
        """Initialize the indexer with validated application settings.

        Args:
            settings: Settings providing ``watched_dirs``, ``exclusions``,
                ``embedding``, and resolved XDG paths.
        """
        self.settings = settings
        self.lock_path = settings.paths.state_dir / LOCK_FILENAME

    def run(self) -> SyncSummary:
        """Acquire the writer lock, initialize SQLite, discover files, and sync changes.

        Returns:
            ``SyncSummary`` describing new, modified, unchanged, deleted, and failed files.

        Raises:
            IndexLockError: If another process already holds ``index.lock``.
            DatabaseError: If database initialization or compatibility checks fail.
        """
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)

        with self.lock_path.open("a+") as lock_file:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise IndexLockError(
                    f"Another indexing process is already running (lock: {self.lock_path})."
                ) from exc

            try:
                db_path = self.settings.paths.data_dir / DB_FILENAME
                with SQLiteDatabase(db_path) as db:
                    db.initialize(self.settings.embedding)
                    discovery_result = Discovery(self.settings).discover_files()
                    return Syncer(FileRegistry(db.connection)).sync(discovery_result)
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
