"""Smoke tests for SpotMyFile structured logging and thin CLI skeleton."""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from spotmyfile.cli import main
from spotmyfile.logging_config import LOG_FILENAME, LOGGER_NAME, configure_logging


def test_importing_modules_does_not_mutate_root_logger_or_create_dirs(tmp_path: Path) -> None:
    """Module imports must not pollute the root logger or create XDG directories."""
    env = {
        **os.environ,
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
    }
    script = (
        "import logging; "
        "root = logging.getLogger(); "
        "before = (len(root.handlers), root.level); "
        "import spotmyfile, spotmyfile.config, spotmyfile.db, "
        "spotmyfile.logging_config, spotmyfile.cli; "
        "after = (len(root.handlers), root.level); "
        "assert before == after, f'{before} != {after}'"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    for subdir in ("cfg", "data", "cache", "state"):
        assert not (tmp_path / subdir).exists()


def test_configure_logging_writes_structured_json_without_root_mutation(tmp_path: Path) -> None:
    """Structured file logging writes JSON lines under state_dir without mutating root."""
    root_logger = logging.getLogger()
    handlers_before = list(root_logger.handlers)
    log_dir = tmp_path / "state"

    logger = configure_logging(log_dir, level=logging.INFO)
    logger.info("hello structured log")

    # Reconfiguring should replace handlers rather than duplicating them.
    logger_again = configure_logging(log_dir, level=logging.DEBUG)
    assert logger_again is logger
    assert len(logger.handlers) == 2
    assert logger.name == LOGGER_NAME
    assert logger.propagate is False
    assert list(root_logger.handlers) == handlers_before

    log_file = log_dir / LOG_FILENAME
    assert log_file.exists()
    payload = json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[0])
    assert payload["level"] == "INFO"
    assert payload["logger"] == LOGGER_NAME
    assert payload["message"] == "hello structured log"
    assert "timestamp" in payload

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


def test_cli_help_lists_all_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    """``spotmyfile --help`` exits cleanly and advertises all four subcommands."""
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    for subcommand in ("index", "search", "status", "schedule"):
        assert subcommand in output


@pytest.mark.parametrize(
    "argv",
    [
        ["index"],
        ["search", "college internship certificate"],
        ["search", "--limit", "5", "resume"],
        ["status"],
        ["schedule"],
    ],
)
def test_cli_subcommands_run_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    """All CLI subcommands parse arguments and exit 0 using isolated XDG state."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    exit_code = main(argv)
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out.strip()
    assert (tmp_path / "state" / "spotmyfile" / LOG_FILENAME).exists()


def test_cli_missing_explicit_config_returns_error_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Passing a missing --config path fails cleanly with exit code 2."""
    exit_code = main(["--config", str(tmp_path / "missing.toml"), "status"])
    stderr = capsys.readouterr().err

    assert exit_code == 2
    assert "Configuration error" in stderr


def test_cli_installed_entrypoint() -> None:
    """Verify the installed ``spotmyfile`` console script runs ``--help``."""
    script_path = Path(sys.executable).parent / "spotmyfile"
    result = subprocess.run(
        [str(script_path), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    for subcommand in ("index", "search", "status", "schedule"):
        assert subcommand in result.stdout
