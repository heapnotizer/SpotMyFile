"""Structured logging setup for SpotMyFile without import-time side effects."""

import json
import logging
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "spotmyfile"
LOG_FILENAME = "spotmyfile.log"
MAX_LOG_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3


class _JsonFormatter(logging.Formatter):
    """Format log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialize a ``logging.LogRecord`` into a single-line JSON string."""
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(log_dir: Path, *, level: int = logging.INFO) -> logging.Logger:
    """Configure file and console handlers on the ``spotmyfile`` logger.

    Does not modify Python's root logger. Calling this function again replaces
    previous handlers on the ``spotmyfile`` logger to avoid duplicate entries.

    Args:
        log_dir: Directory where ``spotmyfile.log`` will be written.
        level: Logging level threshold (e.g. ``logging.INFO`` or ``logging.DEBUG``).

    Returns:
        Configured ``spotmyfile`` ``logging.Logger`` instance.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / LOG_FILENAME

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=MAX_LOG_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(_JsonFormatter())

    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(level)
    console_handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger
