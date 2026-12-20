"""Recursive filesystem discovery, exclusion pruning, and metadata collection."""

import fnmatch
import os
from dataclasses import dataclass, field
from pathlib import Path
from stat import S_ISLNK
from typing import Literal

from spotmyfile.config import ExclusionsConfig, Settings

FileCategory = Literal["document", "image", "other"]

DOCUMENT_EXTENSIONS = frozenset({".pdf", ".txt", ".docx", ".md"})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg"})


@dataclass(frozen=True)
class DiscoveredFile:
    """Filesystem metadata collected for a single discovered file.

    Attributes:
        path: Path to the discovered file.
        filename: Base filename including extension.
        extension: Lowercased file suffix (empty string when none).
        category: MVP category (``"document"``, ``"image"``, or ``"other"``).
        size_bytes: File size in bytes from ``stat()``.
        mtime_ns: Last modification timestamp in nanoseconds from ``stat()``.
    """

    path: Path
    filename: str
    extension: str
    category: FileCategory
    size_bytes: int
    mtime_ns: int


@dataclass(frozen=True)
class DiscoveryFailure:
    """Structured error recorded when a path cannot be traversed or inspected.

    Attributes:
        path: File or directory path where the failure occurred.
        stage: Pipeline stage name (always ``"discover"`` here).
        error_type: Exception class name.
        error_message: Human-readable error message.
    """

    path: Path
    stage: str
    error_type: str
    error_message: str


@dataclass(frozen=True)
class DiscoveryResult:
    """Output of a directory discovery pass.

    Attributes:
        files: List of successfully discovered files.
        failures: List of failures encountered during discovery.
    """

    files: list[DiscoveredFile] = field(default_factory=list)
    failures: list[DiscoveryFailure] = field(default_factory=list)


def classify_file(path: Path) -> FileCategory:
    """Classify a file path into its MVP category by case-insensitive extension.

    Source code and all other unrecognized formats are classified as ``"other"``
    (metadata-only search per MVP scope).

    Args:
        path: Candidate file path.

    Returns:
        ``"document"``, ``"image"``, or ``"other"``.
    """
    ext = path.suffix.lower()
    if ext in DOCUMENT_EXTENSIONS:
        return "document"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    return "other"


def _matches_glob(rel_posix: str, name: str, pattern: str, *, is_dir: bool) -> bool:
    """Match a glob pattern against a relative POSIX path or basename.

    Patterns without ``'/'`` match the file or directory basename at any depth;
    patterns containing ``'/'`` match relative to the watched root. A trailing
    ``'/'`` restricts matching to directories.
    """
    if pattern.endswith("/"):
        if not is_dir:
            return False
        pattern = pattern.rstrip("/")

    if "/" not in pattern:
        return fnmatch.fnmatchcase(name, pattern)

    if fnmatch.fnmatchcase(rel_posix, pattern):
        return True
    # Allow leading '**/' to match paths at the watched root as well as subfolders.
    if pattern.startswith("**/") and fnmatch.fnmatchcase(rel_posix, pattern[3:]):
        return True
    return False


def is_excluded(
    path: Path,
    exclusions: ExclusionsConfig,
    *,
    watched_dir: Path | None = None,
    is_dir: bool = False,
) -> bool:
    """Check whether ``path`` matches any configured exclusion rule.

    Evaluates exact directory components, exact filenames, case-insensitive
    file extensions (including compound suffixes like ``.tar.gz``), and globs
    without substring false positives (e.g. ``.env`` does not match ``environment.txt``).

    Args:
        path: Candidate file or directory path to test.
        exclusions: Configured exclusion rules.
        watched_dir: Optional root directory containing ``path``. When given,
            directory and glob rules only inspect the subpath inside ``watched_dir``
            so ancestor folders above the root cannot trigger exclusions.
        is_dir: Whether ``path`` represents a directory rather than a file.

    Returns:
        ``True`` if ``path`` should be skipped, otherwise ``False``.
    """
    rel_path = path.relative_to(watched_dir) if watched_dir is not None else path
    if not rel_path.parts:
        return False

    # Inspect all components for directories, but only parent components for files.
    dir_parts = rel_path.parts if is_dir else rel_path.parts[:-1]
    if any(part in exclusions.dirs for part in dir_parts):
        return True

    if not is_dir:
        if path.name in exclusions.files:
            return True

        ext_set = {ext.lower() for ext in exclusions.extensions}
        if path.suffix.lower() in ext_set or (
            len(path.suffixes) > 1 and "".join(path.suffixes).lower() in ext_set
        ):
            return True

    rel_posix = rel_path.as_posix()
    return any(
        _matches_glob(rel_posix, path.name, pattern, is_dir=is_dir) for pattern in exclusions.globs
    )


class Discovery:
    """Walks configured ``watched_dirs`` and collects non-excluded file metadata."""

    def __init__(self, settings: Settings) -> None:
        """Initialize discovery with validated application settings.

        Args:
            settings: Settings providing ``watched_dirs`` and ``exclusions``.
        """
        self.settings = settings

    def discover_files(self) -> DiscoveryResult:
        """Traverse configured ``watched_dirs`` without following symlinks.

        Excluded directories are pruned before descending. Individual file or
        directory errors are recorded in ``DiscoveryResult.failures`` so the
        rest of the scan continues safely.

        Returns:
            ``DiscoveryResult`` containing discovered files and any failures.
        """
        files: list[DiscoveredFile] = []
        failures: list[DiscoveryFailure] = []
        seen_paths: set[Path] = set()

        for directory in self.settings.watched_dirs:
            if not directory.exists():
                failures.append(
                    DiscoveryFailure(
                        path=directory,
                        stage="discover",
                        error_type="FileNotFoundError",
                        error_message=f"Watched directory not found: {directory}",
                    )
                )
                continue

            if not directory.is_dir():
                failures.append(
                    DiscoveryFailure(
                        path=directory,
                        stage="discover",
                        error_type="NotADirectoryError",
                        error_message=f"Watched path is not a directory: {directory}",
                    )
                )
                continue

            def _record_walk_error(exc: OSError, root_dir: Path = directory) -> None:
                failed_path = Path(exc.filename) if exc.filename else root_dir
                failures.append(
                    DiscoveryFailure(
                        path=failed_path,
                        stage="discover",
                        error_type=type(exc).__name__,
                        error_message=str(exc),
                    )
                )

            for root, dirnames, filenames in os.walk(
                directory,
                followlinks=False,
                onerror=_record_walk_error,
            ):
                root_path = Path(root)
                # Prune symlinked and excluded directories in place so os.walk never enters them.
                dirnames[:] = sorted(
                    dirname
                    for dirname in dirnames
                    if not (root_path / dirname).is_symlink()
                    and not is_excluded(
                        root_path / dirname,
                        self.settings.exclusions,
                        watched_dir=directory,
                        is_dir=True,
                    )
                )

                for filename in sorted(filenames):
                    file_path = root_path / filename
                    if is_excluded(
                        file_path,
                        self.settings.exclusions,
                        watched_dir=directory,
                        is_dir=False,
                    ):
                        continue
                    if file_path in seen_paths:
                        continue

                    try:
                        # Single lstat avoids redundant syscalls and catches Python 3.12 errors.
                        stat_result = file_path.stat(follow_symlinks=False)
                    except OSError as exc:
                        failures.append(
                            DiscoveryFailure(
                                path=file_path,
                                stage="discover",
                                error_type=type(exc).__name__,
                                error_message=str(exc),
                            )
                        )
                        continue

                    if S_ISLNK(stat_result.st_mode):
                        continue

                    seen_paths.add(file_path)
                    files.append(
                        DiscoveredFile(
                            path=file_path,
                            filename=file_path.name,
                            extension=file_path.suffix.lower(),
                            category=classify_file(file_path),
                            size_bytes=stat_result.st_size,
                            mtime_ns=stat_result.st_mtime_ns,
                        )
                    )

        return DiscoveryResult(files=files, failures=failures)
