from discord import Permissions

from utils.server.antinuke import RateTracker, over_limit, is_dangerous, gained_dangerous, DEFAULT_LIMITS


def test_limits_within_window():
    tracker = RateTracker()
    counts = [tracker.hit(1, 7, "channel_delete", i, now=float(i), window=30) for i in range(3)]
    assert counts == [1, 2, 3]
    assert not over_limit("channel_delete", 2, {}) and over_limit("channel_delete", 3, {})
    # old actions fall out of the window
    assert tracker.hit(1, 7, "channel_delete", 9, now=100.0, window=30) == 1
    # limits are per person and per server
    assert tracker.hit(1, 8, "channel_delete", 9, now=100.0, window=30) == 1
    assert tracker.hit(2, 7, "channel_delete", 9, now=100.0, window=30) == 1


def test_custom_limits_and_unknown_actions():
    assert over_limit("ban", 2, {"ban": 1})
    assert not over_limit("ban", DEFAULT_LIMITS["ban"], {})
    assert not over_limit("something_else", 999, {})


def test_recent_actions_are_undone_once():
    tracker = RateTracker()
    tracker.hit(1, 7, "channel_delete", 11, now=1.0, window=30)
    tracker.hit(1, 7, "role_create", 22, now=2.0, window=30)
    tracker.hit(1, 8, "ban", 33, now=2.0, window=30)  # someone else
    assert tracker.take_recent(1, 7) == [("channel_delete", 11), ("role_create", 22)]
    assert tracker.take_recent(1, 7) == []
    # their counters reset too
    assert tracker.hit(1, 7, "channel_delete", 12, now=3.0, window=30) == 1


def test_dangerous_permissions():
    assert is_dangerous(Permissions(administrator=True))
    assert is_dangerous(Permissions(ban_members=True, send_messages=True))
    assert not is_dangerous(Permissions(send_messages=True, attach_files=True))
    assert gained_dangerous(Permissions(send_messages=True), Permissions(send_messages=True, manage_roles=True))
    # already had it, or lost it, not a new grant
    assert not gained_dangerous(Permissions(manage_roles=True), Permissions(manage_roles=True, send_messages=True))
    assert not gained_dangerous(Permissions(administrator=True), Permissions.none())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
