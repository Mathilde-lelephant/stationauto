import base64
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp()
os.environ.update(
    DATABASE_URL=f"sqlite:///{_tmp}/test.db",
    APP_SECRET="test-secret",
    LOCAL_MASTER_KEY=base64.b64encode(os.urandom(32)).decode(),
    INTERNAL_TOKEN="internal-test",
    WORKER_URL="http://worker.test",
    PUBLIC_URL="http://localhost:8000",
)

import pytest  # noqa: E402

from app.db import Base, engine, init_db  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    from app.security import connect_limiter
    connect_limiter.hits.clear()
    Base.metadata.drop_all(engine)
    init_db()
    yield
