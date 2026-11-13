"""Gives check-ins saved before checkin_times existed a timestamp: when that event's check-in message was posted,
or the event's end if the message is gone.

    python -m scripts.backfill_checkin_times          # dry run
    python -m scripts.backfill_checkin_times --apply

Uses MONGO_URI / MONGO_DB_NAME from .env. Only adds missing times, never overwrites one.
"""
import sys
from datetime import datetime, timezone

from pymongo import MongoClient

from env import MONGO_DB_NAME, MONGO_URI


def snowflake_time(message_id: str) -> datetime:
    return datetime.fromtimestamp(((int(message_id) >> 22) + 1420070400000) / 1000, timezone.utc)


def missing_times(doc: dict) -> dict[str, datetime]:
    # an event's earliest check-in post is the closest time we have, its end time if the post is gone
    posted: dict[str, datetime] = dict(doc.get("event_ends", {}))
    for message_id, event in doc.get("attendance_messages", {}).items():
        sent = snowflake_time(message_id).replace(tzinfo=None)  # mongo hands back naive utc
        posted[event] = min(posted.get(event, sent), sent)
    times = doc.get("checkin_times", {})
    return {f"checkin_times.{event}.{user}": posted[event]
            for event, users in doc.get("reaction_attendance", {}).items() if event in posted
            for user in users if user not in times.get(event, {})}


def main(apply: bool):
    assert MONGO_URI, "Missing MONGO_URI"
    col = MongoClient(MONGO_URI)[MONGO_DB_NAME]["society"]
    for doc in col.find({"reaction_attendance": {"$ne": {}}},
                        {"attendance_messages": 1, "reaction_attendance": 1, "checkin_times": 1, "event_ends": 1}):
        update = missing_times(doc)
        skipped = sum(map(len, doc.get("reaction_attendance", {}).values())) - len(update)
        print(f"guild {doc['_id']}: {len(update)} to set, {skipped} already set or no check-in message left")
        if apply and update:
            col.update_one({"_id": doc["_id"]}, {"$set": update})


if __name__ == "__main__":
    assert snowflake_time("175928847299117063") == datetime(2016, 4, 30, 11, 18, 25, 796000, timezone.utc)
    main("--apply" in sys.argv)
