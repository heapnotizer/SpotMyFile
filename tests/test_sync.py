"""Unit tests for incremental change detection and registry synchronization."""

import os
from pathlib import Path

import pytest

from spotmyfile.config import EmbeddingConfig, Settings, XdgPaths
from spotmyfile.db import DB_FILENAME, FileRegistry, SQLiteDatabase
from spotmyfile.discovery import Discovery, DiscoveryFailure, DiscoveryResult
from spotmyfile.syncer import Syncer, SyncSummary, compute_sha256


def _setup_env(tmp_path: Path) -> tuple[Settings, Path]:
    docs = tmp_path / "docs"
    docs.mkdir()
    paths = XdgPaths(
        config_dir=tmp_path / "cfg",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    settings = Settings(watched_dirs=(docs,), embedding=EmbeddingConfig(), paths=paths)
    return settings, docs


def test_sync_inserts_new_files_and_skips_unchanged_hashing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """New files are hashed and saved as pending; unchanged files skip hashing."""
    settings, docs = _setup_env(tmp_path)
    doc = docs / "report.txt"
    doc.write_text("hello world", encoding="utf-8")
    expected_hash = compute_sha256(doc)

    with SQLiteDatabase(settings.paths.data_dir / DB_FILENAME) as db:
        db.initialize(settings.embedding)
        registry = FileRegistry(db.connection)
        syncer = Syncer(registry)

        first = syncer.sync(Discovery(settings).discover_files())
        assert first == SyncSummary(new=1)

        row = registry.get_file(str(doc))
        assert row is not None
        assert row["status"] == "pending"
        assert row["content_hash"] == expected_hash

        def _fail_if_called(path: Path) -> str:
            raise AssertionError(f"Should not hash unchanged file: {path}")

        monkeypatch.setattr("spotmyfile.syncer.compute_sha256", _fail_if_called)
        second = syncer.sync(Discovery(settings).discover_files())
        assert second == SyncSummary(unchanged=1)


def test_sync_touched_file_preserves_status_and_updates_mtime(tmp_path: Path) -> None:
    """Changing mtime without changing bytes updates metadata and keeps status indexed."""
    settings, docs = _setup_env(tmp_path)
    doc = docs / "notes.md"
    doc.write_text("same content", encoding="utf-8")

    with SQLiteDatabase(settings.paths.data_dir / DB_FILENAME) as db:
        db.initialize(settings.embedding)
        registry = FileRegistry(db.connection)
        syncer = Syncer(registry)

        syncer.sync(Discovery(settings).discover_files())
        existing = registry.get_file(str(doc))
        assert existing is not None
        registry.register_file(
            file_path=str(doc),
            filename=existing["filename"],
            extension=existing["extension"],
            category=existing["category"],
            size_bytes=existing["size_bytes"],
            mtime_ns=existing["mtime_ns"],
            content_hash=existing["content_hash"],
            status="indexed",
            indexed_at="2026-01-01T00:00:00+00:00",
        )

        new_mtime_ns = existing["mtime_ns"] + 5_000_000_000
        os.utime(doc, ns=(new_mtime_ns, new_mtime_ns))

        summary = syncer.sync(Discovery(settings).discover_files())
        assert summary == SyncSummary(unchanged=1)

        updated = registry.get_file(str(doc))
        assert updated is not None
        assert updated["status"] == "indexed"
        assert updated["indexed_at"] == "2026-01-01T00:00:00+00:00"
        assert updated["mtime_ns"] == new_mtime_ns


def test_sync_modified_file_updates_hash_and_resets_status(tmp_path: Path) -> None:
    """Changing file bytes updates content_hash and resets status to pending."""
    settings, docs = _setup_env(tmp_path)
    doc = docs / "draft.txt"
    doc.write_text("version 1", encoding="utf-8")

    with SQLiteDatabase(settings.paths.data_dir / DB_FILENAME) as db:
        db.initialize(settings.embedding)
        registry = FileRegistry(db.connection)
        syncer = Syncer(registry)

        syncer.sync(Discovery(settings).discover_files())
        old_row = registry.get_file(str(doc))
        assert old_row is not None
        registry.register_file(
            file_path=str(doc),
            filename=old_row["filename"],
            extension=old_row["extension"],
            category=old_row["category"],
            size_bytes=old_row["size_bytes"],
            mtime_ns=old_row["mtime_ns"],
            content_hash=old_row["content_hash"],
            status="indexed",
            indexed_at="2026-01-01T00:00:00+00:00",
        )

        doc.write_text("version 2 is longer", encoding="utf-8")
        summary = syncer.sync(Discovery(settings).discover_files())
        assert summary == SyncSummary(modified=1)

        new_row = registry.get_file(str(doc))
        assert new_row is not None
        assert new_row["status"] == "pending"
        assert new_row["indexed_at"] is None
        assert new_row["content_hash"] != old_row["content_hash"]


def test_sync_deletes_removed_files_and_clears_stale_failures(tmp_path: Path) -> None:
    """Files absent from a healthy scan are deleted along with their failure rows."""
    settings, docs = _setup_env(tmp_path)
    keep = docs / "keep.txt"
    gone = docs / "gone.txt"
    keep.write_text("stay", encoding="utf-8")
    gone.write_text("bye", encoding="utf-8")

    with SQLiteDatabase(settings.paths.data_dir / DB_FILENAME) as db:
        db.initialize(settings.embedding)
        registry = FileRegistry(db.connection)
        syncer = Syncer(registry)

        syncer.sync(Discovery(settings).discover_files())
        registry.record_failure(str(gone), "hash", "OSError", "old error")

        gone.unlink()
        summary = syncer.sync(Discovery(settings).discover_files())
        assert summary == SyncSummary(unchanged=1, deleted=1)
        assert registry.get_file(str(keep)) is not None
        assert registry.get_file(str(gone)) is None
        assert registry.list_failures() == []


def test_sync_records_failures_without_pruning_affected_entries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Discovery and hashing failures are persisted and never cause false deletions."""
    settings, docs = _setup_env(tmp_path)
    protected = docs / "protected.txt"
    bad = docs / "bad.txt"
    protected.write_text("safe", encoding="utf-8")

    with SQLiteDatabase(settings.paths.data_dir / DB_FILENAME) as db:
        db.initialize(settings.embedding)
        registry = FileRegistry(db.connection)
        syncer = Syncer(registry)

        syncer.sync(Discovery(settings).discover_files())

        # Failed discovery of the watched dir must record the failure once and keep existing rows.
        failed_result = DiscoveryResult(
            files=[],
            failures=[
                DiscoveryFailure(
                    path=docs,
                    stage="discover",
                    error_type="PermissionError",
                    error_message="denied",
                )
            ],
        )
        summary = syncer.sync(failed_result)
        assert summary == SyncSummary(failed=1)
        assert registry.get_file(str(protected)) is not None
        assert len(registry.list_failures(stage="discover")) == 1

        # Hashing failure on a new file records a failure without aborting the sync.
        bad.write_text("unreadable", encoding="utf-8")

        def _flaky_hash(path: Path) -> str:
            if path == bad:
                raise PermissionError("cannot read")
            return compute_sha256(path)

        monkeypatch.setattr("spotmyfile.syncer.compute_sha256", _flaky_hash)
        summary2 = syncer.sync(Discovery(settings).discover_files())
        assert summary2 == SyncSummary(unchanged=1, failed=1)
        assert registry.get_file(str(protected)) is not None
        assert registry.get_file(str(bad)) is None
        assert len(registry.list_failures(stage="hash")) == 1
