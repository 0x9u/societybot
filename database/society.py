from decimal import Decimal

from pydantic import (
    BaseModel,
    Field,
    ConfigDict,
    field_serializer,
    field_validator
)

from pymongo.results import UpdateResult
from motor.motor_asyncio import AsyncIOMotorClientSession

from .collection import Collection

from typing import Literal, Any

from datetime import (date as python_date, datetime)
from uuid import uuid4

from bisect import insort_right

import logging

# BUG: RACE CONDITIONS, need to change to commit only once

# protect transaction with some sort of lock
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

    
class SocietyDatabase(Collection[SocietyConfig]):
    async def add_receipt_id_to_lookup(self, oid: str, event_id: str, file_id: str):
        await self._col.update_one(
            {"_id" : oid},
            {
                "$push": {
                    f"receipts_lookup.{event_id}": file_id
                    }
            }
        )
    
    async def remove_archived_transactions(self, oid: str, archive: int) -> bool:
        res = await self._col.update_one(
            {"_id": oid},
            {
                "$unset" : {
                    f"archive_transactions.{archive}" : ""
                } 
            }
        )
        
        return res.modified_count > 0
    
    async def add_form_editor(self, oid: str, email: str):
        await self._col.update_one(
            {"_id": oid},
            {
                "$addToSet" : {
                    "form_editors" : email.lower()
                },
                "$setOnInsert" : SocietyConfig(id=oid).model_dump(by_alias=True, exclude="form_editors")
            },
            upsert=True
        )
    
    async def remove_form_editor(self, oid:str, email: str):
        await self._col.update_one(
            {"_id": oid},
            {
                "$pull" : {
                    "form_editors" : email.lower()
                },
                "$setOnInsert" : SocietyConfig(id=oid).model_dump(by_alias=True, exclude="form_editors")
            },
            upsert=True
        )

    async def set_form_id_for_event(self, oid: str, event_id: str, form_id: str):
        await self._col.update_one(
            {"_id": oid},
            {
                "$set" : {
                    f"form_id_lookup.{event_id}" : form_id
                }
            }
        )
    
    async def prepare_event(self, oid: str, event_id: str, discord_event_id : int | None) -> SocietyConfig:
        society = await self.get_by_id(oid) or SocietyConfig(oid=oid)
        
        async with await self._client.start_session() as session:                
            session.start_transaction()
            try:
                # create new config if doesnt exist
                await self._col.update_one(
                    {"_id" : oid},
                    { "$setOnInsert": society.model_dump(by_alias=True) },
                    upsert=True,
                    session=session
                )
                
                await self._col.update_one(
                    {
                        "_id" : oid,
                        f"receipts_lookup.{event_id}" : {
                            "$exists" : False
                        },
                        f"event_transactions.{event_id}" : {
                            "$exists" : False
                        }
                    } + (
                            {
                                f"discord_event_id_lookup.{event_id}" : { "$exists" : False }
                            } if discord_event_id is not None else {}
                        ),
                    {
                        "$set" : {
                            {
                                f"receipts_lookup.{event_id}" : []   
                            }
                            +
                            {
                                f"event_transactions.{event_id}" : []
                            }
                            +
                            ({
                                f"discord_event_id_lookup.{event_id}" : discord_event_id
                            } if discord_event_id is not None else {})
                        }
                    },
                    session=session
                )
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return society
    
    async def cull_event(self, oid: str, event_id: str) -> SocietyConfig | None:
        society = await self.get_by_id(oid)
        
        if event_id not in society.form_id_lookup:
            return None
        
        async with await self._client.start_session() as session:
            session.start_transaction()
            # delete all transactions that aren't in ledger array
            try:
                to_delete = []
                
                # TODO: migrate this to mongodb instead
                for transaction_id in society.event_transactions[event_id]:
                    if transaction_id not in society.transactions:
                        to_delete.append()
                
                await self._col.update_one(
                    { "_id" : oid }, 
                    {
                        "$set" : {
                            f"transactions.{transaction_id}.receipt_id" : None
                            for transaction_id in society.event_transactions[event_id]
                        }
                    },
                    session=session
                )
                
                await self._col.update_one(
                    {"_id" : oid},
                    {
                        "$unset" : {
                                f"transactions.{transaction_id}"  : ""
                                for transaction_id in to_delete
                        } + {
                            f"receipt_transaction_lookup.{receipt_id}" : ""
                                for receipt_id in society.receipts_lookup[event_id]
                        } + {
                            f"receipts_lookup.{event_id}": "",
                            f"discord_event_id_lookup.{event_id}": "",
                            f"form_id_lookup.{event_id}" : ""   
                        }
                    },
                    session=session
                )
                
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return society
    
    async def add_transaction(self, oid: str, transaction: Transaction, push_to_ledger: bool = False) -> str | None:
        society = await self.get_by_id(oid) or SocietyConfig(id=oid)
        
        if transaction.event_id is not None and transaction.event_id not in society.receipts_lookup:
            return f"You need to run `/society prepare_event {transaction.event_id}` first"
        
        if transaction.portfolio is not None and transaction.portfolio not in society.portfolios:
            return f"You need to run `/society create_portfolio {transaction.portfolio}` first"
        
        if transaction.type == "DR" and transaction.receipt_id is None:
           return "Receipt id is required for expense." 
        
        if (transaction.receipt_id is not None and 
            transaction.receipt_id not in society.receipts_lookup[transaction.event_id]):
            return "You cannot add a non-existing receipt to a transaction."
        
        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                await self._col.update_one(
                    {"_id" : oid},
                    {
                        "$push": {
                            (f"event_transactions.{transaction.event_id}"
                                if transaction.event_id is not None and not push_to_ledger
                                else
                                "ledger_transactions") : transaction.id
                        }
                    },
                    session=session
                )
                
                if transaction.portfolio is not None:
                    await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$push": {
                                f"portfolio_transactions.{transaction.portfolio}": transaction.id
                            }
                        },
                        session=session
                    )
                
                if transaction.receipt_id is not None:
                    await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$push": {
                                f"receipts_lookup.{transaction.event_id}": transaction.receipt_id
                            }
                        },
                        session=session
                    )
                
                await self._col.update_one(
                    {"_id" : oid},
                    {
                        "$set" : {
                            f"transactions.{transaction.id}": transaction.model_dump(
                                by_alias=True
                            )
                        }
                    },
                    session=session
                )
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return None # to be explicit

    async def patch_transaction(self, oid: str, transaction: Transaction):
        await self._col.update_one(
            {"_id" : oid},
            {
                "$set" : {
                    f"transactions.{transaction.id}": transaction.model_dump(
                        by_alias=True,
                        exclude_unset=True
                    )
                }
            }
        )
    
    async def delete_transaction(self, oid: str, transaction_id: str) -> Transaction | None:
        document = await self._col.find_one({"_id" : oid})
        if not document:
            return None
        
        raw_transaction = document["transactions"].get(transaction_id)
        if raw_transaction is None:
            return None
        
        transaction = Transaction.model_validate(raw_transaction)
        
        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                res : UpdateResult
                if transaction.event_id is not None:
                    res = await self._col.update_one(
                            {"_id" : oid},
                            {
                                "$pull" : {
                                    f"event_transactions.{transaction.event_id}": transaction.id
                                }
                            },
                            session=session
                        )
                else:
                    res = await self._col.update_one(
                            {"_id" : oid},
                            {
                                "$pull" : {
                                    "ledger_transactions": transaction.id
                                }
                            },
                            session=session
                        )
                
                modified = res.modified_count > 0
                
                if not modified:        
                    logging.warning(f"Event {transaction.event_id} does not exist.")
                    
                if transaction.portfolio is not None:
                    res = await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$pull" : {
                                f"portfolio_transactions.{transaction.portfolio}": transaction.id
                            }
                        },
                        session=session
                    )
                    if res.modified_count == 0:
                        logging.warning(f"Portfolio {transaction.portfolio} does not exist.")
                
                if transaction.receipt_id is not None:
                    res = await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$unset" : {
                                f"receipt_transaction_lookup.{transaction.receipt_id}": ""
                            }
                        },
                        session=session
                    )
                    
                    res2 = await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$pull" : {
                                f"receipts_lookup.{transaction.event_id}": transaction.id
                            }
                        },
                        session=session
                    )
                    if res.modified_count == 0 or res2.modified_count == 0:
                        logging.warning(f"Receipt {transaction.receipt_id} does not exist.")
                
                res = await self._col.update_one(
                    {"_id" : oid},
                    {
                        "$unset" : {
                            f"transactions.{transaction_id}": ""
                        }
                    },
                    session=session
                )
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return transaction
    
    async def commit_events_to_ledger(self, oid: str, event_id: str) -> SocietyConfig | None:        
        society = await self.get_by_id(oid)
        if not society:
            return None
        
        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                
                event_transactions = society.event_transactions.get(event_id)
                if event_transactions is None:
                    return None
                
                self.__check_archive(event_transactions[-1])
                # its fine to not fetch again
                
                # O(n^2)
                for transaction_id in event_transactions:
                    
                    transaction_fy = society.fy_label(self.transactions[transaction_id].date)

                    await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$addToSet" : {
                                (
                                    f"archive_transactions.{transaction_fy}"
                                    if transaction_fy != society.financial_year
                                    else "ledger_transactions"
                                ): transaction_id
                            }
                        },
                        session=session
                    )

                    
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return society
    
    async def __check_archive(self, society: SocietyConfig,
                              transaction: Transaction,
                              session: AsyncIOMotorClientSession):
        # check whether we need to archive
        transaction_fy = society.fy_label(transaction.date)
        if society.financial_year != transaction_fy:
            # NOTE: DOESN'T COVER COMMITING EVENT TRANSACTIONS TO GLBOAL LEDGER
            # NOTE: TO BE DONE IN A DIFFERENT FUNCTION
            await self._col.update_one(
                {"_id" : society.id},
                {
                    "$set" : {
                        f"archive_transactions.{society.financial_year}": society.ledger_transactions
                    }
                },
                session=session
            )
            await self._col.update_one(
                {"_id" : society.id},
                {
                    "$set" : {
                        "ledger_transactions": []
                    }
                },
                session=session
            )
            await self._col.update_one(
                {"_id" : society.id},
                {
                    "$set" : {
                        "financial_year": transaction_fy
                    }
                },
                session=session
            )
