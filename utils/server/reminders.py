import re
from datetime import datetime, timedelta

from utils.society.portal import parse_local
from config import config

UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
DURATION = re.compile(r"(\d+)\s*(s|m|h|d|w)", re.IGNORECASE)
MAX_AHEAD = timedelta(days=config.limits.reminder_max_days)
MIN_AHEAD = timedelta(seconds=30)

def parse_when(text: str, now: datetime) -> datetime | None:
    # "10m", "2h30m", "1d", "1w" from now, or "YYYY-MM-DD HH:MM" in society time; None if it can't be read
    text = text.strip()
    parts = DURATION.findall(text)
    try:
        if parts and DURATION.sub("", text).strip() == "":
            when = now + timedelta(seconds=sum(int(n) * UNITS[u.lower()] for n, u in parts))
        else:
            when = parse_local(text)
    except (ValueError, OverflowError):  # huge durations overflow timedelta/datetime
        return None
    if not (now + MIN_AHEAD <= when <= now + MAX_AHEAD):
        return None
    return when
