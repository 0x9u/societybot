from pydantic import BaseModel, Field, ConfigDict, field_validator, field_serializer
from .collection import Collection
from .verify import decrypt_field, encrypt_field

from typing import Any

class RubricConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    session_id: str
    society_id: str = ""

    title: str = ""
    content: str = ""
    color: int = 0

    channel_id: int = 0
    message_id: int = 0
    cron_time: str = "0 12 * * *"

    @field_validator("session_id", mode="before")
    @classmethod
    def decrypt_session_id(cls, v: Any) -> Any:
        return decrypt_field(v)

    @field_serializer("session_id")
    def encrypt_session_id(self, v: str) -> str:
        return encrypt_field(v)

class RubricDatabase(Collection[RubricConfig]):
    async def remove_legacy_email(self):
        await self._col.update_many({"email": {"$exists": True}}, {"$unset": {"email": ""}})
