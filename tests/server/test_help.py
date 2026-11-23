from types import SimpleNamespace

from discord import ActivityType, CustomActivity, Streaming

from cogs.server.help import chunk_lines, category_of
from cogs.server.status import to_activity
from config import StatusConfig
from modals.server_utils.welcome_msg_form import is_valid_url
from utils.categories import GAMES, OTHER


def test_chunk_lines():
    assert chunk_lines(["aaa", "bbb", "c"], 7) == ["aaa\nbbb", "c"]  # the newline counts toward the limit
    assert chunk_lines(["aaa", "bbb"], 6) == ["aaa", "bbb"]
    assert chunk_lines(["x" * 10, "y"], 5) == ["x" * 10, "y"]  # an oversized line still gets its own chunk
    assert chunk_lines([], 5) == []


def test_category_of():
    assert category_of(SimpleNamespace(extras={"category": GAMES})) == GAMES  # type: ignore[arg-type]
    assert category_of(SimpleNamespace(extras={})) == OTHER  # type: ignore[arg-type]
    assert category_of(SimpleNamespace(extras={"category": "typo"})) == OTHER  # type: ignore[arg-type]


def test_to_activity():
    stream = to_activity(StatusConfig(type="streaming", name="s", url="https://twitch.tv/x"))
    assert isinstance(stream, Streaming) and stream.url == "https://twitch.tv/x"
    assert isinstance(to_activity(StatusConfig(type="custom", name="hi")), CustomActivity)
    listening = to_activity(StatusConfig(type="listening", name="music"))
    assert listening.type == ActivityType.listening and listening.name == "music"  # type: ignore[attr-defined]


def test_is_valid_url():
    assert is_valid_url("https://example.com/a.png")
    assert is_valid_url("http://example.com")
    assert not is_valid_url("ftp://example.com/a.png")
    assert not is_valid_url("example.com/a.png")
    assert not is_valid_url("https://")
    assert not is_valid_url("http://[::1")  # urlparse raises ValueError


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_welcome_goes_to_the_first_channel_the_bot_can_post_in():
    from types import SimpleNamespace as NS
    from cogs.server.help import welcome_channel

    def channel(can):
        return NS(permissions_for=lambda _: NS(send_messages=can, embed_links=can))
    closed, open_ = channel(False), channel(True)
    assert welcome_channel(NS(me=None, system_channel=closed, text_channels=[closed, open_])) is open_
    assert welcome_channel(NS(me=None, system_channel=None, text_channels=[closed])) is None


def test_help_lists_the_permission_from_the_check():
    from cogs.server.help import gen_command_str
    from cogs.society.transactions import Transactions
    from database import Permission
    command = Transactions.cull_transactions  # type: ignore[attr-defined]
    assert f"needs `{Permission.EXEC.name}`" in gen_command_str(command)
