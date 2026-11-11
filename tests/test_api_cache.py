from redis.exceptions import ConnectionError as RedisConnectionError

from database.cache import RedisCache
from database.rubric import MembershipRedisCache
from tests.society.harness import FakeRedis


class DownRedis:
    async def get(self, key):
        raise RedisConnectionError("down")

    async def set(self, key, value, ex=None):
        raise RedisConnectionError("down")


async def test_answers_are_saved_but_misses_and_outages_are_not():
    calls = []

    async def fetch(value):
        calls.append(value)
        return value

    cache = RedisCache(FakeRedis())  # type: ignore[arg-type]
    assert await cache.json("k", 60, lambda: fetch({"a": [1]})) == {"a": [1]}
    assert await cache.json("k", 60, lambda: fetch("changed")) == {"a": [1]}
    assert await cache.json("none", 60, lambda: fetch(None)) is None
    assert await cache.json("none", 60, lambda: fetch("now")) == "now"
    assert calls == [{"a": [1]}, None, "now"]

    assert await RedisCache(DownRedis()).json("k", 60, lambda: fetch(1)) == 1  # type: ignore[arg-type]
    assert await RedisCache(None).json("k", 60, lambda: fetch(2)) == 2


async def test_clear_only_removes_its_own_keys():
    redis = FakeRedis()
    cache, members = RedisCache(redis), MembershipRedisCache(redis)  # type: ignore[arg-type]
    await cache.json("lyrics:a", 60, lambda: _value("x"))
    await cache.json("xkcd:1", 60, lambda: _value("y"))
    redis.store["membership_cache:1"] = "{}"

    assert await cache.clear() == 2
    assert list(redis.store) == ["membership_cache:1"]
    assert await members.clear() == 1 and redis.store == {}
    assert await RedisCache(None).clear() == 0


async def _value(v):
    return v
