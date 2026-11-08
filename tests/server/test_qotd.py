from datetime import date, datetime, timezone
from types import SimpleNamespace

from discord.utils import time_snowflake

from utils.server.qotd import TZ, parse_time, sent_on, beats, top_reaction_count, quote_embed


def test_parse_time():
    assert parse_time("21:00") == (21, 0) and parse_time("7:05") == (7, 5)
    assert parse_time("24:00") is None and parse_time("21_0") is None and parse_time("noon") is None


def test_sent_on_reads_the_id_in_sydney_time():
    # 11pm UTC on the 9th is the morning of the 10th in Sydney
    message_id = time_snowflake(datetime(2026, 11, 9, 23, 0, tzinfo=timezone.utc))
    assert sent_on(message_id) == date(2026, 11, 10)


def test_beats():
    today = date(2026, 11, 10)
    current = {"day": "2026-11-10", "reaction_count": 4}
    assert beats(None, 1, today) and not beats(None, 0, today)
    assert beats(current, 5, today) and not beats(current, 4, today)
    assert beats({"day": "2026-11-09", "reaction_count": 99}, 1, today)  # yesterday's top doesn't block today


def test_quote_embed():
    reaction = lambda emoji, count: SimpleNamespace(emoji=emoji, count=count)
    message = SimpleNamespace(
        content="cats are liquid https://x.com/cat.png", jump_url="https://discord.com/channels/1/2/3",
        reactions=[reaction("😂", 3), reaction("💀", 7)], attachments=[], created_at=datetime.now(TZ),
        author=SimpleNamespace(display_name="ash", display_avatar=SimpleNamespace(url="https://x.com/a.png")))
    embed = quote_embed(message)
    assert top_reaction_count(message) == 7
    assert [f.name for f in embed.fields] == ["💀", "😂"]  # most reacted first
    assert embed.image.url == "https://x.com/cat.png" and "Jump to message" in embed.description
    assert top_reaction_count(SimpleNamespace(reactions=[])) == 0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
