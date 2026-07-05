from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection

from typing import Optional, Dict, List

class SocietyConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")

    # for now, rubric id to form id
    default_form_id: Optional[str] = None
    form_id_lookup : Dict[str, str] = {}
    
    # accounting
    portfolios : List[str] = [] # basically branches in git
    
    # TODO: hot swappable providers (rn hardcoded)
    

class SocietyDatabase(Collection[SocietyConfig]):
    pass

