"""Thin command-line interface for SpotMyFile decoupled from core engine logic."""

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from spotmyfile.config import ConfigError, Settings, load_config
from spotmyfile.db import DatabaseError
from spotmyfile.indexer import Indexer, IndexLockError
from spotmyfile.logging_config import configure_logging


def _run_index(args: argparse.Namespace, settings: Settings, logger: logging.Logger) -> int:
    """Run single-writer discovery and registry synchronization."""
    logger.info("index command invoked (watched_dirs=%d)", len(settings.watched_dirs))
    try:
        summary = Indexer(settings).run()
    except (IndexLockError, DatabaseError) as exc:
        logger.error("index failed: %s", exc)
        print(f"Indexing failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"Index sync complete: {summary.new} new, {summary.modified} modified, "
        f"{summary.unchanged} unchanged, {summary.deleted} deleted, {summary.failed} failed."
    )
    return 0


def _run_search(args: argparse.Namespace, settings: Settings, logger: logging.Logger) -> int:
    """Placeholder handler for hybrid search (M4–M6)."""
    logger.info("search command invoked (query=%r, limit=%d)", args.query, args.limit)
    print(f"Search is not implemented yet for query: {args.query!r} (scheduled for M4–M6).")
    return 0


def _run_status(args: argparse.Namespace, settings: Settings, logger: logging.Logger) -> int:
    """Placeholder handler for index health and metadata reporting (M7)."""
    logger.info("status command invoked (data_dir=%s)", settings.paths.data_dir)
    print("Status reporting is not implemented yet (scheduled for M7).")
    return 0


def _run_schedule(args: argparse.Namespace, settings: Settings, logger: logging.Logger) -> int:
    """Placeholder handler for daily systemd user-timer setup (M7)."""
    logger.info("schedule command invoked")
    print("Background scheduling is not implemented yet (scheduled for M7).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser for the ``spotmyfile`` CLI.

    Returns:
        Configured ``argparse.ArgumentParser`` with subcommands.
    """
    parser = argparse.ArgumentParser(
        prog="spotmyfile",
        description="Local-first hybrid file discovery for Linux.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to a TOML configuration file (defaults to XDG config path).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging output.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    index_parser = subparsers.add_parser("index", help="Discover and index configured directories.")
    index_parser.set_defaults(handler=_run_index)

    search_parser = subparsers.add_parser("search", help="Search the existing local index.")
    search_parser.add_argument("query", help="Natural-language search query.")
    search_parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum number of results to return (default: 10).",
    )
    search_parser.set_defaults(handler=_run_search)

    status_parser = subparsers.add_parser("status", help="Show local index status and metadata.")
    status_parser.set_defaults(handler=_run_status)

    schedule_parser = subparsers.add_parser(
        "schedule",
        help="Manage automatic daily background indexing.",
    )
    schedule_parser.set_defaults(handler=_run_schedule)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``spotmyfile`` command-line interface.

    Args:
        argv: Optional sequence of CLI arguments (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code (``0`` on success, ``2`` on configuration errors).
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        settings = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    level = logging.DEBUG if args.verbose else logging.INFO
    logger = configure_logging(settings.paths.state_dir, level=level)
    return int(args.handler(args, settings, logger))
