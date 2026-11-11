from redis.exceptions import ConnectionError as RedisConnectionError

from database.cache import RedisCache
from tests.society.harness import FakeRedis
from utils.society.society import forget_event, recent_events, remember_event


async def test_disabled_or_unreachable_cache_is_a_noop():
    class DownRedis:
        async def get(self, *a, **k): raise RedisConnectionError("down")
        set = delete = get

    for cache in (RedisCache(None), RedisCache(DownRedis())):  # type: ignore[arg-type]
        await cache.set("k", [1], 60)
        await cache.delete("k")
        assert await cache.get("k") is None


async def test_cache_round_trips_json():
    cache = RedisCache(FakeRedis())  # type: ignore[arg-type]
    await cache.set("k", {"a": [1, "b"]}, 60)
    assert await cache.get("k") == {"a": [1, "b"]}


async def test_recent_events_most_recent_first_without_duplicates():
    await remember_event(1, "Picnic", "1")
    await remember_event(1, "Karaoke", "2")
    await remember_event(1, "Picnic", "1")
    await remember_event(2, "Other guild", "9")
    assert await recent_events(1) == [("Picnic", "1"), ("Karaoke", "2")]
    await forget_event(1, "1")
    assert await recent_events(1) == [("Karaoke", "2")]
    for i in range(30):
        await remember_event(3, f"Event {i}", str(i))
    assert len(await recent_events(3)) == 25 and (await recent_events(3))[0] == ("Event 29", "29")
