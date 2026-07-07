from decimal import Decimal

from pydantic import (
    BaseModel,
    Field,
    ConfigDict,
    field_serializer,
    field_validator
)

from .collection import Collection

from typing import Literal, Any

from datetime import (date as python_date, datetime)
from uuid import uuid4

from bisect import insort_right

import logging

class Transaction(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)
    id: str = Field(default_factory=lambda: str(uuid4()), alias="_id")
    
    # decimal to avoid floating point errors
    amount: Decimal = Decimal("0")
    gst_amount: Decimal = Decimal("0")
    description: str = "No description"
    date: python_date = python_date.today()
    category : str = "Other"
    
    # CR = credit (expense), DR = debit (profit)
    type : Literal["CR", "DR"]
    
    # for indexing
    portfolio : str | None = None
    # will become None once commited to global ledger
    event_id : str | None = None
    receipt_id : str | None = None
    
    def __lt__(self, other : "Transaction"):
        return self.date < other.date
    
    @field_serializer("amount", "gst_amount")
    def serialize_amount(self, amount : Decimal) -> str:
        return str(amount)
    
    @field_validator("amount", "gst_amount", mode="before")
    @classmethod
    def validate_amount(cls, amount : Any) -> Any:
        return Decimal(amount).quantize(Decimal("0.01"))
    
    # since pydantic doesn't support date serialization
    @field_serializer("date")
    def serialize_date(self, date : python_date) -> datetime:
        return datetime.combine(date, datetime.min.time())

class SocietyConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)

    # guild id, automatically use guild name for society name
    id: int = Field(alias="_id")

    # for now, rubric id to form id
    
    # NOTE: default form id can become None if default form id somehow gets
    # deleted
    default_form_id: str | None = None
    form_id_lookup : dict[str, str] = Field(default_factory=dict)

    # event id to discord event id
    discord_event_id_lookup : dict[str, int] = Field(default_factory=dict)
    # (event or portfolio id) to receipts file id
    receipts_lookup: dict[str, list[str]] = Field(default_factory=dict)
    # receipt to transaction
    receipt_transaction_lookup: dict[str, str] = Field(default_factory=dict)

    # emails of who can edit/view the form responses
    form_editors: list[str] = Field(default_factory=list)
    
    # accounting
    portfolios : list[str] = Field(default_factory=list) # basically branches in git
    
    # TODO: hot swappable providers (rn hardcoded)

    # transactions
    transactions : dict[str, Transaction] = Field(default_factory=dict)
    
    # ledger and portfolio are synced together (excluding transaction related events for portfolios)
    # TODO: order transactions by date
    
    ledger_transactions : list[str] = Field(default_factory=list)
    portfolio_transactions : dict[str, list[str]] = Field(default_factory=dict)
    
    event_transactions : dict[str, list[str]] = Field(default_factory=dict)
    
    financial_year: int = python_date.today().year
    financial_year_end: tuple[int, int] = (12, 31)
    
    # TODO: define financial year -> transactions past financial year are put in archive (can be deleted)
    archive_transactions : dict[str, list[str]] = Field(default_factory=dict)
    
    # when the latest transaction is recorded to be over the financial year, archive occurs automatically
    def fy_label(self, d: python_date) -> int:
        end_year = d.year + 1 if (d.month, d.day) >= self.financial_year_end else d.year
        return end_year
    
    def prepare_event(self, event_id: str, discord_event_id: int):
        self.discord_event_id_lookup[event_id] = discord_event_id
        
        if event_id not in self.event_transactions:
            self.event_transactions[event_id] = []
        if event_id not in self.receipts_lookup:
            self.receipts_lookup[event_id] = []
    
    def add_transaction(self, transaction: Transaction) -> str | None:
        if transaction.event_id is not None and transaction.event_id not in self.receipts_lookup:
            return f"You need to run `/society prepare_event {transaction.event_id}` first"
        
        if transaction.portfolio is not None and transaction.portfolio not in self.portfolios:
            return f"You need to run `/society create_portfolio {transaction.portfolio}` first"
        
        if transaction.type == "DR" and transaction.receipt_id is None:
           return "Receipt id is required for expense." 
        
        if (transaction.receipt_id is not None and 
            transaction.receipt_id not in self.receipts_lookup[transaction.event_id]):
            return "You cannot add a non-existing receipt to a transaction."
        
        if transaction.event_id is not None:
            insort_right(self.event_transactions[transaction.event_id], transaction.id)
        else:
            insort_right(self.ledger_transactions, transaction.id)
        
        if transaction.portfolio is not None:
            insort_right(self.portfolio_transactions[transaction.portfolio], transaction.id)
        
        if transaction.receipt_id is not None:
            self.receipt_transaction_lookup[transaction.receipt_id] = transaction.id
        
        self.transactions[transaction.id] = transaction
        
        return None # to be explicit

    def check_archive(self, transaction: Transaction):
        # check whether we need to archive
        transaction_fy = self.fy_label(transaction.date)
        if self.financial_year != transaction_fy:
            # NOTE: DOESN'T COVER COMMITING EVENT TRANSACTIONS TO GLBOAL LEDGER
            # NOTE: TO BE DONE IN A DIFFERENT FUNCTION
            self.archive_transactions[self.financial_year] = self.ledger_transactions
            self.ledger_transactions = []
            self.financial_year = transaction_fy
    
    def commit_events_to_ledger(self, event_id: str):        
        transactions = self.event_transactions[event_id]
        self.check_archive(transactions[-1])
        
        # O(n^2)
        for transaction_id in transactions:
            
            transaction_fy = self.fy_label(self.transactions[transaction_id].date)
            dest_transactions : list[str]
            if transaction_fy != self.financial_year:
                dest_transactions = self.archive_transactions.setdefault(transaction_fy, [])
            else:
                dest_transactions = self.ledger_transactions
            
            if transaction_id in dest_transactions:
                continue
            insort_right(dest_transactions, transaction_id)
    
    def delete_transaction(self, transaction_id: str) -> Transaction | None:
        if transaction_id not in self.transactions:
            return None
        
        transaction = self.transactions[transaction_id]
        
        try:
            if transaction.event_id is not None:
                self.event_transactions[transaction.event_id].remove(transaction.id)
            else:
                self.ledger_transactions.remove(transaction.id)
        except ValueError:
            logging.warning(f"Event {transaction.event_id} does not exist.")
            
        if transaction.portfolio is not None:
            try:
                self.portfolio_transactions[transaction.portfolio].remove(transaction.id)
            except ValueError:
                logging.warning(f"Portfolio {transaction.portfolio} does not exist.")
        
        try:
            if transaction.receipt_id is not None:
                del self.receipt_transaction_lookup[transaction.receipt_id]
                self.receipts_lookup[transaction.event_id].remove(transaction.id)
        except (KeyError, ValueError):
            logging.warning(f"Receipt {transaction.receipt_id} does not exist.")
        
        del self.transactions[transaction.id]
        return transaction
    
class SocietyDatabase(Collection[SocietyConfig]):
    pass

