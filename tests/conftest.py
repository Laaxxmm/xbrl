"""Shared pytest fixtures for the xbrl-cs-tool suite."""

import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

# Tests must be deterministic and must never spend money on the live model.
# create_app() loads .env, which may contain a real ANTHROPIC_API_KEY; blank it
# before that happens (load_dotenv never overrides an existing value). Set
# XBRL_LIVE_TESTS=1 to opt in to the live classifier evaluation.
if not os.environ.get("XBRL_LIVE_TESTS"):
    os.environ["ANTHROPIC_API_KEY"] = ""
# .env may also set the optional shared password: the wizard tests drive the
# local single-user tool, with no login step
os.environ["XBRL_ACCESS_PASSWORD"] = ""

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
