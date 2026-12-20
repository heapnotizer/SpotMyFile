"""Unit tests for SpotMyFile configuration loading, XDG paths, and exclusions."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from spotmyfile.config import (
    ConfigError,
    EmbeddingConfig,
    ExclusionsConfig,
    Settings,
    XdgPaths,
    get_xdg_paths,
    load_config,
)
from spotmyfile.discovery import is_excluded


def test_get_xdg_paths_respects_env_without_creating_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify Linux XDG directories resolve cleanly without side effects on disk."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    paths = get_xdg_paths()

    assert paths.config_dir == tmp_path / "cfg" / "spotmyfile"
    assert paths.data_dir == tmp_path / "data" / "spotmyfile"
    assert paths.cache_dir == tmp_path / "cache" / "spotmyfile"
    assert paths.state_dir == tmp_path / "state" / "spotmyfile"
    assert paths.config_file == tmp_path / "cfg" / "spotmyfile" / "config.toml"

    for directory in (paths.config_dir, paths.data_dir, paths.cache_dir, paths.state_dir):
        assert not directory.exists()


def test_default_watched_dirs_uses_current_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify default watched_dirs resolves HOME at instantiation time."""
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = Settings()
    assert settings.watched_dirs == (tmp_path / "Documents",)


def test_load_config_returns_defaults_when_default_file_missing(tmp_path: Path) -> None:
    """Missing default XDG config returns defaults without creating config.toml."""
    xdg = XdgPaths(
        config_dir=tmp_path / "cfg",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )

    settings = load_config(paths=xdg)

    assert settings.paths == xdg
    assert settings.embedding == EmbeddingConfig()
    assert settings.llm.enabled is False
    assert not xdg.config_file.exists()


def test_load_config_partial_override_preserves_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify partial TOML overrides keep defaults for omitted keys and expand '~'."""
    monkeypatch.setenv("HOME", str(tmp_path))
    config_file = tmp_path / "custom.toml"
    config_file.write_text(
        'watched_dirs = ["~/Notes"]\n\n[exclusions]\nglobs = ["*.log"]\n',
        encoding="utf-8",
    )

    settings = load_config(config_file)

    assert settings.watched_dirs == (tmp_path / "Notes",)
    assert settings.exclusions.globs == ("*.log",)
    assert ".git" in settings.exclusions.dirs
    assert settings.embedding.dimensions == 384


def test_load_config_example_toml_is_valid() -> None:
    """Verify checked-in config.example.toml conforms to Settings schema."""
    example_path = Path(__file__).resolve().parent.parent / "config.example.toml"
    settings = load_config(example_path)
    assert settings.embedding.model == "BAAI/bge-small-en-v1.5"
    assert settings.embedding.dimensions == 384
    assert settings.llm.enabled is False


def test_settings_are_immutable() -> None:
    """Verify config models cannot be mutated after creation."""
    settings = Settings()
    with pytest.raises(ValidationError):
        settings.embedding = EmbeddingConfig(dimensions=512)  # type: ignore[misc]


def test_load_config_missing_explicit_path_raises(tmp_path: Path) -> None:
    """Missing explicit --config path raises ConfigError instead of falling back."""
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "does-not-exist.toml")


def test_load_config_invalid_toml_raises(tmp_path: Path) -> None:
    """Malformed TOML raises ConfigError."""
    bad_file = tmp_path / "broken.toml"
    bad_file.write_text("watched_dirs = [", encoding="utf-8")

    with pytest.raises(ConfigError, match="Invalid TOML"):
        load_config(bad_file)


def test_load_config_directory_path_raises(tmp_path: Path) -> None:
    """Passing a directory as config_path raises ConfigError."""
    with pytest.raises(ConfigError, match="Unable to read"):
        load_config(tmp_path)


@pytest.mark.parametrize(
    "toml_text",
    [
        'watch_dirs = ["~/Documents"]',
        '[paths]\nconfig_dir = "/tmp"',
        "[embedding]\ndimentions = 384",
        "[embedding]\ndimensions = 0",
        "[embedding]\ndimensions = -10",
        "[embedding]\ndimensions = true",
        '[embedding]\nmodel = "   "',
        '[exclusions]\nglobs = "*.log"',
        '[exclusions]\nextensions = ["tmp"]',
        '[exclusions]\ndirs = [""]',
        "watched_dirs = []",
        'watched_dirs = ["   "]',
        "[llm]\nenabled = true",
    ],
)
def test_load_config_rejects_invalid_values_and_types(tmp_path: Path, toml_text: str) -> None:
    """Reject typos, wrong types, and invalid field values with ConfigError."""
    cfg_file = tmp_path / "invalid.toml"
    cfg_file.write_text(toml_text, encoding="utf-8")

    with pytest.raises(ConfigError):
        load_config(cfg_file)


def test_load_config_accepts_enabled_llm_with_model(tmp_path: Path) -> None:
    """Enabled LLM succeeds when provider, base_url, and model are non-empty."""
    cfg_file = tmp_path / "llm.toml"
    cfg_file.write_text('[llm]\nenabled = true\nmodel = "llama3.2"\n', encoding="utf-8")

    settings = load_config(cfg_file)

    assert settings.llm.enabled is True
    assert settings.llm.model == "llama3.2"


def test_is_excluded_directory_rules_and_root_isolation() -> None:
    """Directory rules match inside watched_dir without matching ancestor dirs or substrings."""
    rules = ExclusionsConfig()
    watched = Path("/home/user/.cache/notes")

    assert is_excluded(watched, rules, watched_dir=watched, is_dir=True) is False
    assert is_excluded(watched / "todo.txt", rules, watched_dir=watched) is False
    assert is_excluded(watched / ".git", rules, watched_dir=watched, is_dir=True) is True
    assert is_excluded(watched / "sub/.git/config", rules, watched_dir=watched) is True
    assert is_excluded(watched / "environment/info.txt", rules, watched_dir=watched) is False
    assert is_excluded(watched / "venv_notes/info.txt", rules, watched_dir=watched) is False


def test_is_excluded_exact_filenames_prevent_substring_matches() -> None:
    """Excluding .env skips .env without falsely excluding environment.txt."""
    rules = ExclusionsConfig()
    watched = Path("/docs")

    assert is_excluded(watched / ".env", rules, watched_dir=watched) is True
    assert is_excluded(watched / "sub/.DS_Store", rules, watched_dir=watched) is True
    assert is_excluded(watched / "environment.txt", rules, watched_dir=watched) is False
    assert is_excluded(watched / "my.env", rules, watched_dir=watched) is False


def test_is_excluded_extensions_case_insensitive_and_compound() -> None:
    """Extension matching is case-insensitive and supports multi-part extensions."""
    rules = ExclusionsConfig(extensions=(".tmp", ".tar.gz"))
    watched = Path("/docs")

    assert is_excluded(watched / "draft.TMP", rules, watched_dir=watched) is True
    assert is_excluded(watched / "archive.tar.gz", rules, watched_dir=watched) is True
    assert is_excluded(watched / "archive.tmp.txt", rules, watched_dir=watched) is False
    assert is_excluded(watched / "notes.gz", rules, watched_dir=watched) is False


def test_is_excluded_glob_patterns() -> None:
    """Glob rules handle basename, relative subpath, recursive, and directory-only patterns."""
    rules = ExclusionsConfig(globs=("draft_*.docx", "private/*", "**/*.bak", "build/"))
    watched = Path("/docs")

    assert is_excluded(watched / "draft_1.docx", rules, watched_dir=watched) is True
    assert is_excluded(watched / "2025/draft_2.docx", rules, watched_dir=watched) is True
    assert is_excluded(watched / "final_draft_1.docx", rules, watched_dir=watched) is False

    assert is_excluded(watched / "private/secret.pdf", rules, watched_dir=watched) is True
    assert is_excluded(watched / "work/private/secret.pdf", rules, watched_dir=watched) is False

    assert is_excluded(watched / "notes.bak", rules, watched_dir=watched) is True
    assert is_excluded(watched / "sub/notes.bak", rules, watched_dir=watched) is True

    assert is_excluded(watched / "build", rules, watched_dir=watched, is_dir=True) is True
    assert is_excluded(watched / "build", rules, watched_dir=watched, is_dir=False) is False
