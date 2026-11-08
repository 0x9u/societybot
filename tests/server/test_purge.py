from types import SimpleNamespace

from cogs.server.purge import wanted


def message(author_id=1, content="Hello there", pinned=False, bot=False):
    return SimpleNamespace(author=SimpleNamespace(id=author_id, bot=bot), content=content, pinned=pinned)


def test_pinned_messages_are_always_kept():
    assert not wanted(message(pinned=True), None, None, False)


def test_filters_all_have_to_match():
    assert wanted(message(), None, None, False)
    assert wanted(message(), 1, "HELLO", False)
    assert not wanted(message(), 2, None, False)
    assert not wanted(message(), None, "bye", False)
    assert not wanted(message(), None, None, True)
    assert wanted(message(bot=True), None, None, True)
