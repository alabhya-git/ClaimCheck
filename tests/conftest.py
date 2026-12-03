"""Test setup: an isolated SQLite database and the local reader. No AI calls."""
import os
import sys
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="claimcheck-test-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["CLAIMCHECK_READER"] = "local"
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ["CLAIMCHECK_RUNS_PER_HOUR"] = "100000"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from app import db  # noqa: E402
from app.seed import ensure_seeded, reset_demo  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _db():
    ensure_seeded()
    yield


@pytest.fixture()
def fresh():
    """A fresh data epoch for every test that needs one."""
    return reset_demo("pytest")
