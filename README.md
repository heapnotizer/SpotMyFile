# SpotMyFile (`rewrite-v2`)

SpotMyFile is a local-first, offline-capable hybrid file discovery application for Linux.

> **Status:** Active clean rewrite on `rewrite-v2`. **M1 (Project Foundation)** and **M2 (File Discovery & Registry)** are complete (configuration, SQLite bootstrap/registry, recursive discovery, incremental sync, writer locking, and CLI discovery entrypoint). Text extraction, chunking, and search come in M3–M6. The legacy prototype remains preserved on `master`.

## Architecture & Planning Docs

- [Product Scope](docs/product-scope.md)
- [Software Requirements (SRS)](docs/requirements.md)
- [High-Level Design (HLD)](docs/hld.md)
- [Legacy Implementation Audit](docs/implementation-audit.md)

## Development Setup (Linux, Python >= 3.12)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Configuration & Data Locations

SpotMyFile follows the Linux XDG Base Directory specification and uses TOML for configuration (see [config.example.toml](config.example.toml)):

- **Config:** `~/.config/spotmyfile/config.toml` (optional; defaults apply if missing)
- **Database:** `~/.local/share/spotmyfile/spotmyfile.db`
- **Cache:** `~/.cache/spotmyfile/`
- **Logs & lock:** `~/.local/state/spotmyfile/` (`spotmyfile.log`, `index.lock`)

## CLI Usage

```bash
spotmyfile --help
spotmyfile index
spotmyfile --config /path/to/config.toml index
spotmyfile search "college internship certificate"   # stub (M4–M6)
spotmyfile status                                    # stub (M7)
spotmyfile schedule                                  # stub (M7)
```

## Project Structure

```text
src/spotmyfile/
├── __init__.py
├── cli.py             # Thin argparse CLI entrypoint
├── config.py          # Pydantic v2 config models, XDG paths, TOML loader
├── db.py              # SQLite WAL/sqlite-vec connection, schema, FileRegistry
├── discovery.py       # Recursive walker, exclusion pruning, category classifier
├── indexer.py         # Single-writer lock + DB/discovery/sync orchestrator
├── logging_config.py  # Structured JSON file + stderr console logging
└── syncer.py          # Two-stage stat + SHA-256 incremental registry sync
```

## Quality Checks

```bash
ruff check .
ruff format --check .
pytest -v
```
