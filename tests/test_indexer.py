"""Unit and CLI integration tests for Indexer writer locking and discovery sync."""

import fcntl
from pathlib import Path

import pytest

from spotmyfile.cli import main
from spotmyfile.config import EmbeddingConfig, Settings, XdgPaths
from spotmyfile.db import DB_FILENAME
from spotmyfile.indexer import LOCK_FILENAME, Indexer, IndexLockError
from spotmyfile.syncer import SyncSummary


def _make_settings(tmp_path: Path) -> tuple[Settings, Path]:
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


def test_indexer_creates_db_syncs_files_and_releases_lock(tmp_path: Path) -> None:
    """Running Indexer initializes the DB, syncs files, and releases the lock cleanly."""
    settings, docs = _make_settings(tmp_path)
    (docs / "hello.txt").write_text("hello", encoding="utf-8")

    indexer = Indexer(settings)
    first = indexer.run()
    second = indexer.run()

    assert first == SyncSummary(new=1)
    assert second == SyncSummary(unchanged=1)
    assert (settings.paths.data_dir / DB_FILENAME).exists()


def test_indexer_raises_when_lock_already_held(tmp_path: Path) -> None:
    """A second concurrent indexer run fails cleanly with IndexLockError."""
    settings, _ = _make_settings(tmp_path)
    lock_path = settings.paths.state_dir / LOCK_FILENAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    with lock_path.open("a+") as held_lock:
        fcntl.flock(held_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(IndexLockError, match="already running"):
                Indexer(settings).run()
        finally:
            fcntl.flock(held_lock.fileno(), fcntl.LOCK_UN)

    # Lock should be acquirable again once released.
    assert Indexer(settings).run() == SyncSummary()


def test_indexer_releases_lock_on_exception(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """If an error occurs during indexing, the writer lock is still released."""
    settings, _ = _make_settings(tmp_path)

    def _boom(self: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("spotmyfile.indexer.Discovery.discover_files", _boom)
    with pytest.raises(RuntimeError, match="boom"):
        Indexer(settings).run()

    lock_path = settings.paths.state_dir / LOCK_FILENAME
    with lock_path.open("a+") as check_lock:
        fcntl.flock(check_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(check_lock.fileno(), fcntl.LOCK_UN)


def test_cli_index_runs_sync_and_prints_summary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``spotmyfile index`` initializes DB, syncs watched_dirs, and prints counts."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "resume.pdf").write_bytes(b"pdf")

    cfg_dir = tmp_path / "cfg" / "spotmyfile"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.toml").write_text(
        f'watched_dirs = ["{docs}"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    exit_code = main(["index"])
    out = capsys.readouterr().out

    assert exit_code == 0
    assert "1 new" in out
    assert "0 modified" in out
    assert (tmp_path / "data" / "spotmyfile" / DB_FILENAME).exists()


def test_cli_index_fails_while_locked_but_search_is_unblocked(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``index`` exits 1 while lock is held; ``search`` never waits on the lock."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    lock_path = tmp_path / "state" / "spotmyfile" / LOCK_FILENAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as held_lock:
        fcntl.flock(held_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            index_code = main(["index"])
            index_err = capsys.readouterr().err
            assert index_code == 1
            assert "already running" in index_err

            search_code = main(["search", "certificate"])
            assert search_code == 0
        finally:
            fcntl.flock(held_lock.fileno(), fcntl.LOCK_UN)
