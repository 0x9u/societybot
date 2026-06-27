from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection

from typing import Optional, Dict

class RubricConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")
    session_id: str
    email: str

    title: str = ""
    content: str = ""
    color: int = 0

    channel_id: int = 0
    message_id: int = 0
    cron_time: str = "0 12 * * *"
    
    default_form_id: Optional[str] = None
    form_id_lookup : Dict[str, str] = {}
    

class RubricDatabase(Collection[RubricConfig]):
    pass
