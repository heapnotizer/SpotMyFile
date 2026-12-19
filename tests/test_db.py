"""Unit tests for SQLite database bootstrap, concurrency, and metadata checks."""

import sqlite3
from pathlib import Path

import pytest

from spotmyfile.config import EmbeddingConfig, Settings, XdgPaths
from spotmyfile.db import (
    BUSY_TIMEOUT_MS,
    DB_FILENAME,
    SCHEMA_VERSION,
    DatabaseError,
    IndexCompatibilityError,
    IndexMeta,
    SQLiteDatabase,
)


def _make_settings(tmp_path: Path, embedding: EmbeddingConfig | None = None) -> Settings:
    """Create isolated Settings pointing at temp XDG directories."""
    paths = XdgPaths(
        config_dir=tmp_path / "cfg",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    return Settings(
        watched_dirs=(tmp_path / "docs",),
        embedding=embedding or EmbeddingConfig(),
        paths=paths,
    )


def test_initialize_creates_db_and_index_meta_in_data_dir(tmp_path: Path) -> None:
    """Initialize creates missing data_dir, DB file, and single-row index_meta."""
    settings = _make_settings(tmp_path)
    db_path = settings.paths.data_dir / DB_FILENAME
    assert not db_path.exists()

    with SQLiteDatabase(db_path) as db:
        meta = db.initialize(settings.embedding)

    assert db_path.exists()
    assert meta == IndexMeta(
        schema_version=SCHEMA_VERSION,
        model_id=settings.embedding.model,
        dimensions=settings.embedding.dimensions,
    )


def test_initialize_is_idempotent_with_matching_embedding(tmp_path: Path) -> None:
    """Re-initializing an existing compatible database returns the same metadata."""
    settings = _make_settings(tmp_path)
    db_path = settings.paths.data_dir / DB_FILENAME

    with SQLiteDatabase(db_path) as db:
        first = db.initialize(settings.embedding)

    with SQLiteDatabase(db_path) as db:
        second = db.initialize(settings.embedding)

    assert second == first


def test_connect_configures_wal_foreign_keys_timeout_and_sqlite_vec(tmp_path: Path) -> None:
    """Verify required PRAGMAs and sqlite-vec extension are active on connection."""
    settings = _make_settings(tmp_path)
    db_path = settings.paths.data_dir / DB_FILENAME

    with SQLiteDatabase(db_path) as db:
        db.initialize(settings.embedding)
        conn = db.connection
        assert conn is not None

        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        vec_version = conn.execute("SELECT vec_version()").fetchone()[0]

        assert journal_mode.lower() == "wal"
        assert foreign_keys == 1
        assert busy_timeout == BUSY_TIMEOUT_MS
        assert isinstance(vec_version, str) and vec_version

        conn.execute("CREATE VIRTUAL TABLE test_vec USING vec0(embedding float[2])")
        conn.execute("INSERT INTO test_vec(rowid, embedding) VALUES (1, '[1.0, 0.0]')")
        row = conn.execute(
            "SELECT rowid FROM test_vec "
            "WHERE embedding MATCH '[0.9, 0.1]' ORDER BY distance LIMIT 1"
        ).fetchone()
        assert row is not None and row[0] == 1


@pytest.mark.parametrize("mode", ["read", "write"])
def test_connect_missing_db_raises_without_creating_file(tmp_path: Path, mode: str) -> None:
    """Non-create modes raise FileNotFoundError and leave disk untouched."""
    db_path = tmp_path / "missing" / DB_FILENAME

    with SQLiteDatabase(db_path) as db:
        with pytest.raises(FileNotFoundError):
            db.connect(mode=mode)  # type: ignore[arg-type]

    assert not db_path.exists()
    assert not db_path.parent.exists()


@pytest.mark.parametrize("bad_mode", ["create", "invalid"])
def test_connect_rejects_invalid_mode(tmp_path: Path, bad_mode: str) -> None:
    """Unsupported mode values (including 'create') raise ValueError immediately."""
    with SQLiteDatabase(tmp_path / DB_FILENAME) as db:
        with pytest.raises(ValueError, match="Unsupported connection mode"):
            db.connect(mode=bad_mode)  # type: ignore[arg-type]


def test_connect_when_already_connected_raises(tmp_path: Path) -> None:
    """Calling connect() while already connected raises DatabaseError instead of leaking."""
    settings = _make_settings(tmp_path)
    db_path = settings.paths.data_dir / DB_FILENAME

    with SQLiteDatabase(db_path) as db:
        db.initialize(settings.embedding)
        with pytest.raises(DatabaseError, match="already connected"):
            db.connect(mode="read")


def test_read_mode_blocks_writes(tmp_path: Path) -> None:
    """Read-only mode allows SELECT queries and rejects write statements."""
    settings = _make_settings(tmp_path)
    db_path = settings.paths.data_dir / DB_FILENAME

    with SQLiteDatabase(db_path) as writer:
        writer.initialize(settings.embedding)

    with SQLiteDatabase(db_path) as reader:
        conn = reader.connect(mode="read")
        meta = reader.get_index_meta()
        assert meta.model_id == settings.embedding.model

        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM index_meta")


def test_concurrent_read_succeeds_while_write_transaction_open(tmp_path: Path) -> None:
    """WAL mode lets a reader query committed data while a writer holds an open transaction."""
    settings = _make_settings(tmp_path)
    db_path = settings.paths.data_dir / DB_FILENAME

    with SQLiteDatabase(db_path) as setup:
        setup.initialize(settings.embedding)
        conn = setup.connection
        assert conn is not None
        with conn:
            conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
            conn.execute("INSERT INTO items (id, name) VALUES (1, 'committed')")

    writer = SQLiteDatabase(db_path)
    reader = SQLiteDatabase(db_path)
    try:
        wconn = writer.connect(mode="write")
        wconn.execute("BEGIN IMMEDIATE")
        wconn.execute("INSERT INTO items (id, name) VALUES (2, 'uncommitted')")

        rconn = reader.connect(mode="read")
        rows = rconn.execute("SELECT name FROM items ORDER BY id").fetchall()
        assert [row["name"] for row in rows] == ["committed"]

        wconn.commit()
        rows_after = rconn.execute("SELECT name FROM items ORDER BY id").fetchall()
        assert [row["name"] for row in rows_after] == ["committed", "uncommitted"]
    finally:
        reader.disconnect()
        writer.disconnect()


@pytest.mark.parametrize(
    "other_embedding",
    [
        EmbeddingConfig(model="other/model", dimensions=384),
        EmbeddingConfig(model="BAAI/bge-small-en-v1.5", dimensions=768),
    ],
)
def test_compatibility_check_detects_model_and_dimension_mismatch(
    tmp_path: Path, other_embedding: EmbeddingConfig
) -> None:
    """Mismatched model_id or dimensions raises IndexCompatibilityError."""
    settings = _make_settings(tmp_path)
    db_path = settings.paths.data_dir / DB_FILENAME

    with SQLiteDatabase(db_path) as db:
        db.initialize(settings.embedding)

    with SQLiteDatabase(db_path) as db:
        db.connect(mode="read")
        with pytest.raises(IndexCompatibilityError, match="does not match existing index"):
            db.check_compatibility(other_embedding)

    with SQLiteDatabase(db_path) as db:
        with pytest.raises(IndexCompatibilityError, match="does not match existing index"):
            db.initialize(other_embedding)


def test_context_manager_closes_connection(tmp_path: Path) -> None:
    """Exiting context manager closes the connection and blocks further queries."""
    settings = _make_settings(tmp_path)
    db_path = settings.paths.data_dir / DB_FILENAME

    with SQLiteDatabase(db_path) as db:
        db.initialize(settings.embedding)
        assert db.connection is not None

    assert db.connection is None
    with pytest.raises(DatabaseError, match="not connected"):
        db.get_index_meta()
