from pydantic import BaseModel, ConfigDict, Field

from .collection import Collection


class LogConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    # category -> channel its events are posted in, a missing category is off
    channels: dict[str, int] = Field(default_factory=dict)
    ignored_channels: list[int] = Field(default_factory=list)
    ignored_users: list[int] = Field(default_factory=list)


class ServerLogDatabase(Collection[LogConfig]):
    pass
