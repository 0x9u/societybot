import asyncio
import os
import uuid
from urllib.parse import urlparse

import pytest

from database import database, CoreDB
from database.cache import RedisCache
from database.rubric import MembershipRedisCache
from tests.society.harness import FakeRedis, FakeBot, society_guild, grant

TEST_MONGO_URI = os.getenv("TEST_MONGO_URI")


@pytest.fixture
async def db():
    """Points the shared `database` at a fresh throwaway database on TEST_MONGO_URI, dropped afterwards.
    Needs a replica set (transactions), e.g. `mongod --replSet rs0` + rs.initiate()."""
    if not TEST_MONGO_URI:
        pytest.skip("TEST_MONGO_URI not set")
    # never let a stray prod uri get wiped by the tests
    assert urlparse(TEST_MONGO_URI).hostname in ("localhost", "127.0.0.1", "mongo"), "TEST_MONGO_URI must be local"
    name = f"test_{uuid.uuid4().hex[:12]}"
    original = dict(database.__dict__)
    CoreDB.__init__(database, TEST_MONGO_URI, name)
    database.membership_cache = MembershipRedisCache(FakeRedis())  # type: ignore[arg-type]
    database.cache = RedisCache(FakeRedis())  # type: ignore[arg-type]
    try:
        yield database
    finally:
        await database.client.drop_database(name)
        database.client.close()
        database.__dict__.clear()
        database.__dict__.update(original)


@pytest.fixture(autouse=True)
def no_leftover_form_drafts():
    from modals.society.event_form import _drafts
    _drafts.clear()


@pytest.fixture(autouse=True)
def no_cached_google_lookups():
    # fake drive gives out the same ids every test, a folder or form cached by an earlier test would leak in
    from utils.society.google import clear_caches
    clear_caches()


@pytest.fixture(autouse=True)
def no_sleeping(monkeypatch):
    # pagination and the discord rate limit pauses would make every test take seconds
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda *_args, **_kwargs: real_sleep(0))


@pytest.fixture(autouse=True)
def llm(monkeypatch):
    """the attendance question picker's model, replies with .reply (None is a refusal, so keyword guessing)"""
    from types import SimpleNamespace
    from utils.society import receipts
    fake = SimpleNamespace(reply=None, calls=[])

    def create(**kwargs):
        fake.calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=fake.reply))])
    monkeypatch.setattr(receipts.provider, "client",
                        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    return fake


@pytest.fixture
def bot():
    return FakeBot()


@pytest.fixture
async def soc(db, bot):
    """A society guild where the Exec role has every society permission."""
    from database import Permission
    s = society_guild(bot)
    await grant(s.guild, s.exec_role, Permission.EXEC, Permission.ACCOUNTING, Permission.EVENT,
                Permission.MARKETING, Permission.RUBRIC, Permission.CLAIMS)
    s.bot = bot
    return s
