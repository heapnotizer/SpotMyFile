"""Smoke tests for package installation and core dependency compatibility."""

import sqlite3

import fastembed
import sqlite_vec

import spotmyfile


def test_package_imports() -> None:
    """Verify the package exposes its version."""
    assert isinstance(spotmyfile.__version__, str)
    assert spotmyfile.__version__


def test_sqlite_vec_loads_in_sqlite3() -> None:
    """Verify sqlite3 on Linux can load the sqlite-vec extension and query vectors."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)

        version_row = conn.execute("select vec_version()").fetchone()
        assert version_row is not None
        assert isinstance(version_row[0], str)

        conn.execute("create virtual table vec_items using vec0(embedding float[3])")
        conn.execute("insert into vec_items(rowid, embedding) values (1, '[1.0, 0.0, 0.0]')")
        conn.execute("insert into vec_items(rowid, embedding) values (2, '[0.0, 1.0, 0.0]')")
        match = conn.execute(
            "select rowid, distance from vec_items "
            "where embedding match '[0.9, 0.1, 0.0]' order by distance limit 1"
        ).fetchone()
        assert match is not None
        assert match[0] == 1
    finally:
        conn.close()


def test_fastembed_lists_bge_small_model() -> None:
    """Verify fastembed and ONNX Runtime load cleanly and include lightweight English models."""
    models = fastembed.TextEmbedding.list_supported_models()
    model_names = {m["model"] for m in models}
    assert "BAAI/bge-small-en-v1.5" in model_names
