"""SQLite connection management, bootstrap, and index metadata for SpotMyFile."""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Literal

import sqlite_vec

from spotmyfile.config import EmbeddingConfig

DB_FILENAME = "spotmyfile.db"
BUSY_TIMEOUT_MS = 5000


class DatabaseError(Exception):
    """Raised when the SQLite database cannot be opened, initialized, or queried."""


class IndexCompatibilityError(DatabaseError):
    """Raised when configured embedding settings do not match persisted index metadata."""


@dataclass(frozen=True)
class IndexMeta:
    """Persisted metadata describing the embedding model of an index.

    Attributes:
        model_id: Active embedding model identifier used to build the index.
        dimensions: Vector dimensionality produced by ``model_id``.
    """

    model_id: str
    dimensions: int


class SQLiteDatabase:
    """Manages a SQLite connection configured with WAL mode, foreign keys, and sqlite-vec.

    Attributes:
        db_path: Path to the SQLite database file.
        connection: Active ``sqlite3.Connection``, or ``None`` when disconnected.
    """

    def __init__(self, db_path: Path) -> None:
        """Initialize the database wrapper without opening a connection.

        Args:
            db_path: Target path for the SQLite database file.
        """
        self.db_path = db_path
        self.connection: sqlite3.Connection | None = None

    def __enter__(self) -> "SQLiteDatabase":
        """Enter context manager, returning this database instance."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Close any active connection when exiting a ``with`` block."""
        self.disconnect()

    def _open(self, mode: Literal["read", "write", "create"]) -> sqlite3.Connection:
        """Open and configure the SQLite connection for internal callers."""
        if not self.db_path.exists() and mode != "create":
            raise FileNotFoundError(
                f"Database file not found: {self.db_path}, please run `spotmyfile index` first."
            )

        try:
            if mode == "read":
                uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
                self.connection = sqlite3.connect(uri, uri=True)
            else:
                if mode == "create":
                    self.db_path.parent.mkdir(parents=True, exist_ok=True)
                self.connection = sqlite3.connect(self.db_path)
                # Persist WAL on writable connections so readers and writers don't block.
                self.connection.execute("PRAGMA journal_mode = WAL")

            self.connection.row_factory = sqlite3.Row
            self.connection.execute("PRAGMA foreign_keys = ON")
            self.connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            self.connection.enable_load_extension(True)
            try:
                sqlite_vec.load(self.connection)
            finally:
                self.connection.enable_load_extension(False)
            return self.connection
        except Exception as exc:
            self.disconnect()
            if isinstance(exc, sqlite3.Error):
                raise DatabaseError(f"Failed to connect to database {self.db_path}: {exc}") from exc
            raise

    def connect(self, mode: Literal["read", "write"] = "write") -> sqlite3.Connection:
        """Open an existing SQLite database connection.

        Args:
            mode: Connection mode:
                - ``"read"``: Open the existing database in read-only URI mode.
                - ``"write"``: Open the existing database for reading and writing.

        Returns:
            Configured ``sqlite3.Connection`` instance.

        Raises:
            ValueError: If ``mode`` is not ``"read"`` or ``"write"``.
            FileNotFoundError: If the database does not exist yet.
            DatabaseError: If opening the connection, setting PRAGMAs, or loading
                ``sqlite-vec`` fails.
        """
        if mode not in ("read", "write"):
            raise ValueError(f"Unsupported connection mode: {mode!r}")
        if self.connection is not None:
            raise DatabaseError("Database is already connected; call disconnect() first.")
        return self._open(mode)

    def disconnect(self) -> None:
        """Close the active connection if open and clear the reference."""
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def _require_connection(self) -> sqlite3.Connection:
        """Return the active connection or raise ``DatabaseError`` if closed."""
        if self.connection is None:
            raise DatabaseError("Database is not connected; call connect() or initialize() first.")
        return self.connection

    def initialize(self, embedding: EmbeddingConfig) -> IndexMeta:
        """Create the database and ``index_meta`` table if needed and verify compatibility.

        Args:
            embedding: Configured embedding model settings to store or verify.

        Returns:
            The persisted ``IndexMeta`` row.

        Raises:
            DatabaseError: If initializing the database or reading metadata fails.
            IndexCompatibilityError: If an existing index uses a different model or dimensions.
        """
        if self.connection is None:
            self._open("create")
        conn = self._require_connection()

        try:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS index_meta (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        model_id TEXT NOT NULL,
                        dimensions INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS files (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        path TEXT NOT NULL UNIQUE,
                        filename TEXT NOT NULL,
                        extension TEXT NOT NULL,
                        category TEXT NOT NULL CHECK (category IN ('document', 'image', 'other')),
                        size_bytes INTEGER NOT NULL,
                        mtime_ns INTEGER NOT NULL,
                        content_hash TEXT,
                        status TEXT NOT NULL CHECK (status IN ('pending', 'indexed', 'failed')),
                        indexed_at TEXT,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS failures (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        path TEXT NOT NULL,
                        stage TEXT NOT NULL,
                        error_type TEXT NOT NULL,
                        error_message TEXT NOT NULL,
                        attempts INTEGER NOT NULL DEFAULT 1,
                        last_failed_at TEXT NOT NULL,
                        UNIQUE (path, stage)
                    )
                    """
                )
                row = conn.execute(
                    "SELECT model_id, dimensions FROM index_meta WHERE id = 1"
                ).fetchone()
                if row is None:
                    conn.execute(
                        """
                        INSERT INTO index_meta (id, model_id, dimensions)
                        VALUES (1, ?, ?)
                        """,
                        (embedding.model, embedding.dimensions),
                    )
                    return IndexMeta(
                        model_id=embedding.model,
                        dimensions=embedding.dimensions,
                    )
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to initialize database {self.db_path}: {exc}") from exc

        return self.check_compatibility(embedding)

    def get_index_meta(self) -> IndexMeta:
        """Read the persisted ``index_meta`` row from the database.

        Returns:
            The stored ``IndexMeta`` instance.

        Raises:
            DatabaseError: If disconnected, table is missing, or no metadata row exists.
        """
        conn = self._require_connection()
        try:
            row = conn.execute(
                "SELECT model_id, dimensions FROM index_meta WHERE id = 1"
            ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to read index metadata: {exc}") from exc

        if row is None:
            raise DatabaseError("Index metadata row is missing from index_meta.")

        return IndexMeta(
            model_id=str(row["model_id"]),
            dimensions=int(row["dimensions"]),
        )

    def check_compatibility(self, embedding: EmbeddingConfig) -> IndexMeta:
        """Verify configured embedding settings match the persisted index metadata.

        Args:
            embedding: Configured embedding model settings to validate against the DB.

        Returns:
            The verified ``IndexMeta`` row.

        Raises:
            DatabaseError: If disconnected or metadata cannot be read.
            IndexCompatibilityError: If ``model`` or ``dimensions`` differ from stored metadata.
        """
        meta = self.get_index_meta()
        if meta.model_id != embedding.model or meta.dimensions != embedding.dimensions:
            raise IndexCompatibilityError(
                "Embedding configuration does not match existing index: "
                f"configured ({embedding.model}, {embedding.dimensions} dims) vs "
                f"indexed ({meta.model_id}, {meta.dimensions} dims). "
                "Re-index with a clean database or restore the matching model configuration."
            )
        return meta


class FileRegistry:
    """Repository helpers for the ``files`` registry and ``failures`` ledger tables."""

    def __init__(self, conn: sqlite3.Connection | None) -> None:
        """Initialize the registry around an active SQLite connection."""
        self.conn = conn

    def _require_connection(self) -> sqlite3.Connection:
        if self.conn is None:
            raise DatabaseError("Database is not connected; call connect() or initialize() first.")
        return self.conn

    def register_file(
        self,
        file_path: str,
        filename: str,
        extension: str,
        category: Literal["document", "image", "other"],
        size_bytes: int,
        mtime_ns: int,
        content_hash: str | None = None,
        status: Literal["pending", "indexed", "failed"] = "pending",
        indexed_at: str | None = None,
        updated_at: str | None = None,
    ) -> None:
        """Insert or update a file record keyed by its unique path."""
        conn = self._require_connection()
        timestamp = updated_at or datetime.now(UTC).isoformat()

        sql = """
        INSERT INTO files (
            path, filename, extension, category, size_bytes, mtime_ns,
            content_hash, status, indexed_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
            filename = excluded.filename,
            extension = excluded.extension,
            category = excluded.category,
            size_bytes = excluded.size_bytes,
            mtime_ns = excluded.mtime_ns,
            content_hash = excluded.content_hash,
            status = excluded.status,
            indexed_at = excluded.indexed_at,
            updated_at = excluded.updated_at
        """
        with conn:
            conn.execute(
                sql,
                (
                    file_path,
                    filename,
                    extension,
                    category,
                    size_bytes,
                    mtime_ns,
                    content_hash,
                    status,
                    indexed_at,
                    timestamp,
                ),
            )

    def get_file(self, file_path: str) -> sqlite3.Row | None:
        """Fetch a single file record by path, or ``None`` if absent."""
        conn = self._require_connection()
        return conn.execute("SELECT * FROM files WHERE path = ?", (file_path,)).fetchone()

    def list_files(
        self, status: Literal["pending", "indexed", "failed"] | None = None
    ) -> list[sqlite3.Row]:
        """Return all file records, optionally filtered by status."""
        conn = self._require_connection()
        sql = "SELECT * FROM files"
        params: tuple[str, ...] = ()
        if status is not None:
            sql += " WHERE status = ?"
            params = (status,)
        return conn.execute(sql, params).fetchall()

    def delete_file(self, file_path: str) -> None:
        """Delete a file record by path if present."""
        conn = self._require_connection()
        with conn:
            conn.execute("DELETE FROM files WHERE path = ?", (file_path,))

    def record_failure(
        self, file_path: str, stage: str, error_type: str, error_message: str
    ) -> None:
        """Insert a failure record or increment attempts on repeated failure."""
        conn = self._require_connection()
        now = datetime.now(UTC).isoformat()
        sql = """
        INSERT INTO failures (path, stage, error_type, error_message, last_failed_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(path, stage) DO UPDATE SET
            attempts = attempts + 1,
            last_failed_at = excluded.last_failed_at,
            error_type = excluded.error_type,
            error_message = excluded.error_message
        """
        with conn:
            conn.execute(sql, (file_path, stage, error_type, error_message, now))

    def list_failures(self, stage: str | None = None) -> list[sqlite3.Row]:
        """Return all failure records, optionally filtered by stage."""
        conn = self._require_connection()
        sql = "SELECT * FROM failures"
        params: tuple[str, ...] = ()
        if stage is not None:
            sql += " WHERE stage = ?"
            params = (stage,)
        return conn.execute(sql, params).fetchall()

    def clear_failures_by_path(self, file_path: str) -> None:
        """Remove all failure records associated with ``file_path``."""
        conn = self._require_connection()
        with conn:
            conn.execute("DELETE FROM failures WHERE path = ?", (file_path,))
