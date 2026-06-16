"""Shared pytest fixtures for the xbrl-cs-tool suite."""

import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

DB_PATH = os.path.join(REPO_ROOT, "data", "taxonomy.db")
TAXONOMY_DIR = os.path.join(REPO_ROOT, "taxonomy")


@pytest.fixture(scope="session")
def db_path():
    """Path to the committed taxonomy.db; build it if a fresh checkout lacks it."""
    if not os.path.exists(DB_PATH):
        from taxonomy_index.indexer import index_taxonomy
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        index_taxonomy(TAXONOMY_DIR, DB_PATH)
    return DB_PATH


@pytest.fixture(scope="session")
def db(db_path):
    from taxonomy_index.query import TaxonomyDB
    return TaxonomyDB(db_path)
