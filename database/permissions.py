from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection
from enum import StrEnum

from typing import Dict, List

class Permission(StrEnum):
    PERMISSION = "permission"
    RUBRIC = "rubric"
    VERIFY = "verify"
    ROLE_MENTION = "manage_roles"
    

class PermissionConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)
    id: int = Field(alias="_id")
    permissions : dict[int, List[Permission]] = {}

class PermissionDatabase(Collection[PermissionConfig]):
    pass
