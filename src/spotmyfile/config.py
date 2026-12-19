"""Configuration models, Linux XDG paths, TOML loader, and exclusion rules."""

import fnmatch
import tomllib
from pathlib import Path
from typing import Any

from platformdirs import (
    user_cache_path,
    user_config_path,
    user_data_path,
    user_state_path,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

APP_NAME = "spotmyfile"


class ConfigError(Exception):
    """Raised when configuration cannot be loaded or fails validation."""


class _ConfigModel(BaseModel):
    """Shared base model for SpotMyFile configuration sections.

    Uses ``extra="forbid"`` to catch config typos early and ``frozen=True`` so
    settings snapshots cannot be mutated accidentally after loading.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)


def _default_watched_dirs() -> tuple[Path, ...]:
    """Resolve the default watched directory at instantiation time.

    Deferred into a factory function so changes to ``$HOME`` (for example in
    tests) take effect when ``Settings()`` is constructed rather than at import.
    """
    return (Path("~/Documents").expanduser(),)


class XdgPaths(_ConfigModel):
    """Resolved Linux XDG directories for SpotMyFile without disk side effects.

    Attributes:
        config_dir: User configuration directory (e.g. ``~/.config/spotmyfile``).
        data_dir: Persistent application data directory (e.g. SQLite database).
        cache_dir: Non-essential cache directory (e.g. local model downloads).
        state_dir: Runtime state directory (e.g. application logs).
    """

    config_dir: Path
    data_dir: Path
    cache_dir: Path
    state_dir: Path

    @property
    def config_file(self) -> Path:
        """Default path to the user configuration TOML file."""
        return self.config_dir / "config.toml"


def get_xdg_paths() -> XdgPaths:
    """Return Linux XDG base directories without creating them on disk.

    Returns:
        Resolved ``XdgPaths`` honoring ``XDG_*_HOME`` environment variables.
    """
    return XdgPaths(
        config_dir=user_config_path(APP_NAME),
        data_dir=user_data_path(APP_NAME),
        cache_dir=user_cache_path(APP_NAME),
        state_dir=user_state_path(APP_NAME),
    )


class ExclusionsConfig(_ConfigModel):
    """Rules for skipping directories and files during discovery.

    Attributes:
        dirs: Exact directory names to skip anywhere inside a watched root.
        files: Exact filenames to skip (matched without substring matching).
        extensions: Case-insensitive file suffixes starting with ``"."``.
        globs: Glob patterns matched by basename or relative to watched roots.
    """

    dirs: tuple[StrictStr, ...] = (
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".cache",
    )
    files: tuple[StrictStr, ...] = (".DS_Store", "Thumbs.db", ".env")
    extensions: tuple[StrictStr, ...] = (".tmp", ".swp", ".swo", ".pyc", ".pyo", ".lock")
    globs: tuple[StrictStr, ...] = ()

    @field_validator("dirs", "files", "globs")
    @classmethod
    def _reject_blank_entries(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Ensure exclusion list entries are non-empty strings."""
        if any(not item.strip() for item in values):
            raise ValueError("exclusion entries must not be empty")
        return values

    @field_validator("extensions")
    @classmethod
    def _validate_extensions(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Require each extension entry to start with '.' and name a suffix."""
        if any(not ext.startswith(".") or len(ext.strip()) < 2 for ext in values):
            raise ValueError("extension entries must start with '.' (e.g. '.tmp')")
        return values


class EmbeddingConfig(_ConfigModel):
    """Local embedding model configuration.

    Attributes:
        model: Identifier of the local ONNX/fastembed embedding model.
        dimensions: Vector dimensionality produced by ``model`` (must be > 0).
    """

    model: StrictStr = "BAAI/bge-small-en-v1.5"
    dimensions: StrictInt = Field(default=384, gt=0)

    @field_validator("model")
    @classmethod
    def _reject_blank_model(cls, value: str) -> str:
        """Ensure the configured embedding model identifier is non-blank."""
        if not value.strip():
            raise ValueError("embedding.model must not be empty")
        return value


class LlmConfig(_ConfigModel):
    """Optional local LLM configuration (core features work when disabled).

    Attributes:
        enabled: Whether optional local LLM assistance is enabled.
        provider: Local LLM backend provider name (default ``"ollama"``).
        base_url: Base HTTP URL for the local LLM server.
        model: Model name required whenever ``enabled`` is ``True``.
    """

    enabled: StrictBool = False
    provider: StrictStr = "ollama"
    base_url: StrictStr = "http://127.0.0.1:11434"
    model: StrictStr = ""

    @model_validator(mode="after")
    def _require_fields_when_enabled(self) -> "LlmConfig":
        """Validate provider, base_url, and model only when LLM support is enabled."""
        if not self.enabled:
            return self
        for field_name, value in (
            ("provider", self.provider),
            ("base_url", self.base_url),
            ("model", self.model),
        ):
            if not value.strip():
                raise ValueError(f"llm.{field_name} must not be empty when llm.enabled is true")
        return self


class Settings(_ConfigModel):
    """Validated application settings for a SpotMyFile instance.

    Attributes:
        watched_dirs: Root directories scanned during file discovery.
        exclusions: Ignore patterns applied inside ``watched_dirs``.
        embedding: Local embedding model configuration.
        llm: Optional local LLM integration settings.
        paths: Resolved Linux XDG directories for runtime storage.
    """

    watched_dirs: tuple[Path, ...] = Field(
        default_factory=_default_watched_dirs,
        min_length=1,
    )
    exclusions: ExclusionsConfig = Field(default_factory=ExclusionsConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    paths: XdgPaths = Field(default_factory=get_xdg_paths)

    @field_validator("watched_dirs", mode="before")
    @classmethod
    def _expand_watched_dirs(cls, value: Any) -> Any:
        """Expand '~' in watched directory entries and reject empty strings."""
        if not isinstance(value, (list, tuple)):
            return value
        expanded: list[Path] = []
        for entry in value:
            if isinstance(entry, str):
                if not entry.strip():
                    raise ValueError("watched_dirs entries must not be empty")
                expanded.append(Path(entry).expanduser())
            elif isinstance(entry, Path):
                expanded.append(entry.expanduser())
            else:
                raise ValueError("watched_dirs entries must be strings or Paths")
        return tuple(expanded)


def load_config(config_path: Path | None = None, *, paths: XdgPaths | None = None) -> Settings:
    """Load application settings from TOML, falling back to defaults when unconfigured.

    This function is strictly read-only: if no explicit ``config_path`` is
    provided and the default XDG config file does not exist yet, default
    ``Settings`` are returned without creating files or directories on disk.

    Args:
        config_path: Optional explicit path to a TOML config file (e.g. CLI ``--config``).
        paths: Optional pre-resolved XDG directories (primarily for testing).

    Returns:
        Validated immutable ``Settings`` instance.

    Raises:
        ConfigError: If an explicit ``config_path`` is missing, the file cannot
            be read, TOML syntax is invalid, or schema validation fails.
    """
    resolved_paths = paths or get_xdg_paths()
    if config_path is not None:
        target_path = Path(config_path).expanduser()
        explicit = True
    else:
        target_path = resolved_paths.config_file
        explicit = False

    if not target_path.exists():
        if explicit:
            raise ConfigError(f"Configuration file not found: {target_path}")
        return Settings(paths=resolved_paths)

    try:
        with target_path.open("rb") as file_obj:
            raw = tomllib.load(file_obj)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {target_path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Unable to read configuration file {target_path}: {exc}") from exc

    # XDG paths come from the host environment rather than user TOML keys.
    if "paths" in raw:
        raise ConfigError("Unknown configuration key: paths")

    try:
        return Settings.model_validate({**raw, "paths": resolved_paths})
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc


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
