import pytest

from database import database
from database.cache import RedisCache
from tests.society.harness import FakeRedis


@pytest.fixture(autouse=True)
def fresh_api_cache(monkeypatch):
    # a real redis would carry answers from one test (or a dev's bot) into the next
    monkeypatch.setattr(database, "cache", RedisCache(FakeRedis()))  # type: ignore[arg-type]
