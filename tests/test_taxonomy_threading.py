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


def test_many_threads_reading_at_once_never_corrupt_a_read(db_path):
    """Audit (8 Dec, live filing): the Questions screen fires several requests
    at once, and a SINGLE shared connection interleaved them — sqlite3 raised
    "bad parameter or other API misuse" and half-built rows came back, so the
    CS lost checks and answers to 500s. One connection per thread fixes it."""
    db = TaxonomyDB(db_path, check_same_thread=False)
    errors, seen = [], []

    def worker():
        try:
            for _ in range(150):
                seen.append(db.element("ShareCapital")["name"])
                db.labels("Rent")
                db.calc_children("OtherExpenses")
                db.search("trade receivables", limit=5)
        except Exception as e:                # pragma: no cover - failure path
            errors.append(f"{type(e).__name__}: {e}")

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert set(seen) == {"ShareCapital"} and len(seen) == 8 * 150


def test_each_thread_gets_its_own_connection(db_path):
    db = TaxonomyDB(db_path, check_same_thread=False)
    cons = []
    for _ in range(2):
        t = threading.Thread(target=lambda: cons.append(id(db.con)))
        t.start()
        t.join()
    assert len(set(cons)) == 2                # never the same connection
    guarded = TaxonomyDB(db_path)             # guarded: one connection, as before
    assert guarded.con is guarded.con
