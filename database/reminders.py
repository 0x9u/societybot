from datetime import datetime
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .collection import Collection


class Reminder(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    id: str = Field(default_factory=lambda: uuid4().hex[:8], alias="_id")
    user_id: int
    channel_id: int | None = None  # None for reminders set in dms
    due: datetime
    text: str


class ReminderDatabase(Collection[Reminder, str]):
    async def for_user(self, user_id: int) -> list[Reminder]:
        docs = await self._col.find({"user_id": user_id}).sort("due", 1).to_list(length=None)
        return [Reminder.model_validate(d) for d in docs]

    async def due(self, now: datetime) -> list[str]:
        docs = await self._col.find({"due": {"$lte": now}}, {"_id": 1}).to_list(length=None)
        return [d["_id"] for d in docs]

    async def take(self, reminder_id: str) -> Reminder | None:
        # deleting as we read means a reminder is only ever sent once
        doc = await self._col.find_one_and_delete({"_id": reminder_id})
        return Reminder.model_validate(doc) if doc else None

    async def cancel(self, user_id: int, reminder_id: str) -> bool:
        res = await self._col.delete_one({"_id": reminder_id, "user_id": user_id})
        return res.deleted_count > 0
