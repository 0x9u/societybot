from datetime import datetime, timedelta, timezone

from utils.server.reminders import parse_when
from utils.society.portal import TZ

NOW = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)


def test_durations():
    assert parse_when("10m", NOW) == NOW + timedelta(minutes=10)
    assert parse_when("2h30m", NOW) == NOW + timedelta(hours=2, minutes=30)
    assert parse_when("1d 6h", NOW) == NOW + timedelta(days=1, hours=6)
    assert parse_when("1W", NOW) == NOW + timedelta(weeks=1)


def test_dates_are_society_time():
    when = parse_when("2026-12-01 09:00", NOW)
    assert when == datetime(2026, 12, 1, 9, 0, tzinfo=TZ)


def test_rejects_nonsense_and_out_of_range():
    for text in ("soon", "10 minutes please", "5s", "400d", "2020-01-01 09:00", "abc 5m"):
        assert parse_when(text, NOW) is None, text


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
