# SpotMyFile (`rewrite-v2`)

SpotMyFile is a local-first, offline-capable hybrid file discovery application for Linux.

> **Status:** Active clean rewrite on `rewrite-v2` (M1 — Project Foundation). The legacy prototype remains preserved on `master`.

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

## Quality Checks

```bash
ruff check .
ruff format --check .
pytest -v
```
