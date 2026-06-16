"""Regression: the shared TaxonomyDB connection must be usable from a worker
thread (the Flask dev server handles each request in its own thread). The
single-threaded test client did not exercise this, which let a 500 slip into
the running wizard."""

import threading

import pytest

from taxonomy_index.query import TaxonomyDB


def test_db_created_in_one_thread_usable_in_another(db_path):
    """check_same_thread=False (how the app opens it) -> cross-thread reads ok."""
    db = TaxonomyDB(db_path, check_same_thread=False)
    out = {}

    def worker():
        try:
            out["el"] = db.element("ShareCapital")
            out["search"] = len(db.search("trade receivables", limit=5))
        except Exception as e:               # pragma: no cover - failure path
            out["err"] = e

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert "err" not in out, out.get("err")
    assert out["el"] is not None and out["search"] > 0


def test_default_connection_is_thread_guarded(db_path):
    """Default (check_same_thread=True) still raises across threads — the guard
    is intentional; the app opts out explicitly for the read-only taxonomy."""
    db = TaxonomyDB(db_path)              # default True
    out = {}

    def worker():
        try:
            db.element("ShareCapital")
        except Exception as e:
            out["err"] = type(e).__name__

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert out.get("err") == "ProgrammingError"
