from datetime import date

from database import AhegsEntry, AhegsMeeting
from cogs.society.ahegs import category_for_role, member_hours


def test_category_for_role():
    assert category_for_role(" Executive ") == "EXECUTIVE"
    assert category_for_role("DIRECTOR") == category_for_role("subcommittee") == "SUBCOMMITTEE"
    assert category_for_role("member") is None and category_for_role("") is None


def test_member_hours():
    entry = AhegsEntry(category="EXECUTIVE", position="President", start=date(2026, 1, 1), end=date(2026, 12, 31),
                       hours_adjustment=0.5)
    meetings = [AhegsMeeting(title="a", date=date(2026, 2, 1), hours=0.1, attendee_ids=[7, 8]),
                AhegsMeeting(title="b", date=date(2026, 3, 1), hours=0.2, attendee_ids=[7]),
                AhegsMeeting(title="c", date=date(2026, 4, 1), hours=9, attendee_ids=[8])]
    assert member_hours(7, entry, meetings) == 0.8  # float noise rounded away
    assert member_hours(9, entry, meetings) == 0.5
    entry.hours_adjustment = -1
    assert member_hours(9, entry, []) == -1


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
