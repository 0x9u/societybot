from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .collection import Collection


class QotdConfig(BaseModel):
    # ignore since saved configs still have the old blacklist field
    model_config = ConfigDict(from_attributes=True, extra="ignore", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    channel_id: int
    time: str = "21:00"  # channels messages can be picked from, none until someone opts one in so private channels stay private
    threads: bool = True
    # channels messages can be picked from, none until someone opts one in so private channels stay private
    allowlist: list[int] = Field(default_factory=list)
    # today's most reacted message: {"channel_id", "message_id", "reaction_count", "day"}
    candidate: dict[str, Any] | None = None


class QotdDatabase(Collection[QotdConfig]):
    async def set_fields(self, oid: int, fields: dict[str, Any]) -> bool:
        res = await self._col.update_one({"_id": oid}, {"$set": fields})
        return res.matched_count > 0

    async def set_candidate(self, oid: int, candidate: dict[str, Any]):
        # only if it still beats the saved one, two reactions at once cant let the lower count win
        # ("candidate.day" $ne also matches no candidate)
        await self._col.update_one({"_id": oid, "$or": [{"candidate.day": {"$ne": candidate["day"]}},
                                                        {"candidate.reaction_count": {"$lt": candidate["reaction_count"]}}]},
                                   {"$set": {"candidate": candidate}})

    async def toggle_allowlist(self, oid: int, channel_id: int, add: bool) -> bool:
        res = await self._col.update_one({"_id": oid}, {("$addToSet" if add else "$pull"): {"allowlist": channel_id}})
        return res.modified_count > 0

    async def take_candidate(self, oid: int) -> dict[str, Any] | None:
        # read and clear in one step so a quote only gets posted once
        doc = await self._col.find_one_and_update({"_id": oid, "candidate": {"$ne": None}},
                                                  {"$set": {"candidate": None}})
        return doc.get("candidate") if doc else None

    async def clear_candidate_if(self, oid: int, message_id: int):
        await self._col.update_one({"_id": oid, "candidate.message_id": message_id}, {"$set": {"candidate": None}})
