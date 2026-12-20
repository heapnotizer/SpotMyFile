"""Incremental change detection and SQLite file registry synchronization."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

from spotmyfile.db import FileRegistry
from spotmyfile.discovery import DiscoveryResult


def compute_sha256(path: Path) -> str:
    """Compute the lowercase hexadecimal SHA-256 digest of a file.

    Args:
        path: Path to the file to hash.

    Returns:
        64-character lowercase hex SHA-256 digest.
    """
    with path.open("rb") as file_obj:
        return hashlib.file_digest(file_obj, "sha256").hexdigest()


@dataclass(frozen=True)
class SyncSummary:
    """Counts describing what changed during an incremental registry sync."""

    new: int = 0
    modified: int = 0
    unchanged: int = 0
    deleted: int = 0
    failed: int = 0


class Syncer:
    """Compares discovered files against ``FileRegistry`` using stat + SHA-256."""

    def __init__(self, registry: FileRegistry) -> None:
        """Initialize the syncer with an active ``FileRegistry``.

        Args:
            registry: Connected registry managing ``files`` and ``failures``.
        """
        self.registry = registry

    def sync(self, discovery_result: DiscoveryResult) -> SyncSummary:
        """Synchronize discovered files and failures with the SQLite registry.

        Uses a two-stage check:
        1. Matching ``size_bytes`` and ``mtime_ns`` skips hashing entirely.
        2. Changed metadata triggers SHA-256; matching hashes preserve existing
           ``status`` and ``indexed_at`` instead of marking the file ``pending``.

        Args:
            discovery_result: Output from ``Discovery.discover_files()``.

        Returns:
            ``SyncSummary`` with counts of new, modified, unchanged, deleted,
            and failed entries.
        """
        new_count = 0
        modified_count = 0
        unchanged_count = 0
        deleted_count = 0
        failed_count = 0

        seen_paths: set[str] = set()
        failed_paths: set[Path] = set()

        for failure in discovery_result.failures:
            failed_paths.add(failure.path)
            self.registry.record_failure(
                file_path=str(failure.path),
                stage=failure.stage,
                error_type=failure.error_type,
                error_message=failure.error_message,
            )
            failed_count += 1

        for discovered in discovery_result.files:
            path_str = str(discovered.path)
            seen_paths.add(path_str)
            existing = self.registry.get_file(path_str)

            if (
                existing is not None
                and existing["size_bytes"] == discovered.size_bytes
                and existing["mtime_ns"] == discovered.mtime_ns
            ):
                unchanged_count += 1
                continue

            try:
                content_hash = compute_sha256(discovered.path)
            except OSError as exc:
                failed_paths.add(discovered.path)
                self.registry.record_failure(
                    file_path=path_str,
                    stage="hash",
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
                failed_count += 1
                continue

            if existing is None:
                self.registry.register_file(
                    file_path=path_str,
                    filename=discovered.filename,
                    extension=discovered.extension,
                    category=discovered.category,
                    size_bytes=discovered.size_bytes,
                    mtime_ns=discovered.mtime_ns,
                    content_hash=content_hash,
                    status="pending",
                    indexed_at=None,
                )
                new_count += 1
            elif existing["content_hash"] == content_hash:
                # Metadata changed without byte changes (e.g. file touched); preserve status.
                self.registry.register_file(
                    file_path=path_str,
                    filename=discovered.filename,
                    extension=discovered.extension,
                    category=discovered.category,
                    size_bytes=discovered.size_bytes,
                    mtime_ns=discovered.mtime_ns,
                    content_hash=content_hash,
                    status=existing["status"],
                    indexed_at=existing["indexed_at"],
                )
                unchanged_count += 1
            else:
                self.registry.register_file(
                    file_path=path_str,
                    filename=discovered.filename,
                    extension=discovered.extension,
                    category=discovered.category,
                    size_bytes=discovered.size_bytes,
                    mtime_ns=discovered.mtime_ns,
                    content_hash=content_hash,
                    status="pending",
                    indexed_at=None,
                )
                modified_count += 1

        for row in self.registry.list_files():
            db_path_str = str(row["path"])
            if db_path_str in seen_paths:
                continue
            db_path = Path(db_path_str)
            # Never prune entries covered by a failed directory or unreadable file.
            if any(db_path == fp or db_path.is_relative_to(fp) for fp in failed_paths):
                continue
            self.registry.delete_file(db_path_str)
            self.registry.clear_failures_by_path(db_path_str)
            deleted_count += 1

        return SyncSummary(
            new=new_count,
            modified=modified_count,
            unchanged=unchanged_count,
            deleted=deleted_count,
            failed=failed_count,
        )
