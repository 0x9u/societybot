from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection

from typing import Optional, Dict, List, Literal

from datetime import datetime
from uuid import UUID, uuid4

class Transaction(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)
    id: UUID = Field(default_factory=uuid4, alias="_id")
    amount: int
    description: str
    date: datetime
    category : str
    
    # CR = credit (expense), DR = debit (profit)
    type : Literal["CR", "DR"]
    
    # for indexing
    portfolio : Optional[str] = None
    # will become None once commited to global ledger
    event_id : Optional[str] = None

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

    # transactions
    transactions : Dict[str, Transaction] = {}
    
    # ledger and portfolio are synced together (excluding transaction related events for portfolios)
    # TODO: order transactions by date
    
    ledger_transactions : Dict[str, List[str]] = {}
    portfolio_transactions : Dict[str, List[str]] = {}
    
    event_transactions : Dict[str, List[str]] = {}
    
    financial_year : str
    
    # TODO: define financial year -> transactions past financial year are put in archive (can be deleted)
    archive_transactions : Dict[str, List[str]] = {} 
    

class SocietyDatabase(Collection[SocietyConfig]):
    pass

