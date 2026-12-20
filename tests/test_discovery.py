"""Unit tests for recursive file discovery, pruning, classification, and error handling."""

import os
from pathlib import Path

import pytest

from spotmyfile.config import ExclusionsConfig, Settings, XdgPaths
from spotmyfile.discovery import Discovery, classify_file


def _make_settings(
    tmp_path: Path,
    watched_dirs: tuple[Path, ...],
    exclusions: ExclusionsConfig | None = None,
) -> Settings:
    """Create isolated Settings pointing at temp XDG directories."""
    paths = XdgPaths(
        config_dir=tmp_path / "cfg",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    return Settings(
        watched_dirs=watched_dirs,
        exclusions=exclusions or ExclusionsConfig(),
        paths=paths,
    )


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("report.pdf", "document"),
        ("NOTES.TXT", "document"),
        ("resume.Docx", "document"),
        ("readme.md", "document"),
        ("photo.png", "image"),
        ("scan.JPG", "image"),
        ("avatar.jpeg", "image"),
        ("main.py", "other"),
        ("archive.zip", "other"),
        ("LICENSE", "other"),
    ],
)
def test_classify_file_categories(filename: str, expected: str) -> None:
    """Extensions map case-insensitively to document, image, or other."""
    assert classify_file(Path(filename)) == expected


def test_discover_files_multiple_watched_dirs_and_metadata(tmp_path: Path) -> None:
    """Discovers files recursively across multiple watched dirs and deduplicates overlap."""
    docs = tmp_path / "docs"
    sub = docs / "sub"
    pics = tmp_path / "pics"
    sub.mkdir(parents=True)
    pics.mkdir()

    pdf = docs / "certificate.PDF"
    pdf.write_bytes(b"pdf-data")
    md = sub / "notes.md"
    md.write_text("hello", encoding="utf-8")
    img = pics / "photo.jpeg"
    img.write_bytes(b"img")
    code = sub / "script.py"
    code.write_text("print(1)\n", encoding="utf-8")

    # Include `sub` explicitly as well to ensure overlapping roots are deduplicated.
    settings = _make_settings(tmp_path, watched_dirs=(docs, sub, pics))
    result = Discovery(settings).discover_files()

    assert result.failures == []
    by_path = {entry.path: entry for entry in result.files}
    assert set(by_path) == {pdf, md, img, code}

    assert by_path[pdf].category == "document"
    assert by_path[pdf].extension == ".pdf"
    assert by_path[pdf].size_bytes == len(b"pdf-data")
    assert by_path[pdf].mtime_ns > 0
    assert by_path[img].category == "image"
    assert by_path[code].category == "other"


def test_discover_files_prunes_excluded_dirs_and_skips_excluded_files(tmp_path: Path) -> None:
    """Excluded dirs, files, extensions, and globs are skipped without descending."""
    # Place watched root under an ancestor named `.cache` to verify root isolation.
    docs = tmp_path / ".cache" / "docs"
    git_dir = docs / ".git"
    private_dir = docs / "private"
    env_dir = docs / "environment"
    git_dir.mkdir(parents=True)
    private_dir.mkdir(parents=True)
    env_dir.mkdir(parents=True)

    keep = env_dir / "environment.txt"
    keep.write_text("keep me", encoding="utf-8")
    (git_dir / "config").write_text("skip", encoding="utf-8")
    (docs / ".env").write_text("secret", encoding="utf-8")
    (docs / "draft.TMP").write_text("temp", encoding="utf-8")
    (private_dir / "secret.pdf").write_bytes(b"skip")

    settings = _make_settings(
        tmp_path,
        watched_dirs=(docs,),
        exclusions=ExclusionsConfig(globs=("private/*",)),
    )
    result = Discovery(settings).discover_files()

    assert result.failures == []
    assert [entry.path for entry in result.files] == [keep]


def test_discover_files_skips_symlinks_without_looping(tmp_path: Path) -> None:
    """Symlinked files and directory cycles are safely ignored."""
    docs = tmp_path / "docs"
    docs.mkdir()
    real_file = docs / "real.txt"
    real_file.write_text("ok", encoding="utf-8")

    (docs / "loop_dir").symlink_to(docs, target_is_directory=True)
    (docs / "link.txt").symlink_to(real_file)

    settings = _make_settings(tmp_path, watched_dirs=(docs,))
    result = Discovery(settings).discover_files()

    assert result.failures == []
    assert [entry.path for entry in result.files] == [real_file]


def test_discover_files_records_missing_dir_and_continues(tmp_path: Path) -> None:
    """Missing watched directories and non-directory paths record failures without aborting."""
    docs = tmp_path / "docs"
    docs.mkdir()
    good = docs / "ok.txt"
    good.write_text("ok", encoding="utf-8")

    missing = tmp_path / "missing"
    not_a_dir = tmp_path / "file.txt"
    not_a_dir.write_text("not a dir", encoding="utf-8")

    settings = _make_settings(tmp_path, watched_dirs=(missing, not_a_dir, docs))
    result = Discovery(settings).discover_files()

    assert [entry.path for entry in result.files] == [good]
    failure_types = {f.path: f.error_type for f in result.failures}
    assert failure_types == {
        missing: "FileNotFoundError",
        not_a_dir: "NotADirectoryError",
    }


def test_discover_files_records_stat_error_and_continues(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An OSError while stat-ing one file records a failure and keeps scanning."""
    docs = tmp_path / "docs"
    docs.mkdir()
    bad = docs / "bad.txt"
    good = docs / "good.txt"
    bad.write_text("nope", encoding="utf-8")
    good.write_text("ok", encoding="utf-8")

    real_stat = Path.stat

    def _flaky_stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        if self == bad:
            raise PermissionError("Permission denied")
        return real_stat(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", _flaky_stat)

    settings = _make_settings(tmp_path, watched_dirs=(docs,))
    result = Discovery(settings).discover_files()

    assert [entry.path for entry in result.files] == [good]
    assert len(result.failures) == 1
    assert result.failures[0].path == bad
    assert result.failures[0].error_type == "PermissionError"
