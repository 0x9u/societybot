from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection

from typing import Optional, Dict, List

class SocietyConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")

    # for now, rubric id to form id
    
    # NOTE: default form id can become None if default form id somehow gets
    # deleted
    default_form_id: Optional[str] = None
    form_id_lookup : Dict[str, str] = {}

    # event id to discord event id
    discord_event_id_lookup : Dict[str, str] = {}
    # event to receipts
    receipts_lookup: Dict[str, List[str]] = {}

    # emails of who can edit/view the form responses
    form_editors: List[str] = []
    
    # accounting
    portfolios : List[str] = [] # basically branches in git
    
    # TODO: hot swappable providers (rn hardcoded)
    

class SocietyDatabase(Collection[SocietyConfig]):
    pass

