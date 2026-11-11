from decimal import Decimal, ROUND_HALF_UP

from pydantic import (
    BaseModel,
    Field,
    ConfigDict,
    field_serializer,
    field_validator
)

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError
from pymongo.results import UpdateResult
from motor.motor_asyncio import AsyncIOMotorClientSession

from .collection import Collection
from .verify import decrypt_field, encrypt_field

from typing import Literal, Any, Callable, Coroutine

from datetime import (date as python_date, datetime)
from functools import wraps
from zoneinfo import ZoneInfo
from uuid import uuid4

import asyncio
import logging
import random

MAX_TRANSACTION_ATTEMPTS = 20


class StaleSociety(Exception):
    """The society was read before another write changed it, so the work has to start again."""


def retry_on_conflict[**P, R](method: Callable[P, Coroutine[Any, Any, R]]) -> Callable[P, Coroutine[Any, Any, R]]:
    # a society is one document, so two transactions at once collide and mongo aborts one of them
    # the whole method is re-run, so it reads the society again
    @wraps(method)
    async def run(*args: P.args, **kwargs: P.kwargs) -> R:
        for attempt in range(1, MAX_TRANSACTION_ATTEMPTS):
            try:
                return await method(*args, **kwargs)
            except (PyMongoError, StaleSociety) as error:
                if isinstance(error, PyMongoError) and not error.has_error_label("TransientTransactionError"):
                    raise
                await asyncio.sleep(random.uniform(0, 0.05 * attempt))
        return await method(*args, **kwargs)
    return run

def sydney_today() -> python_date:
    # the server clock may be utc (docker), dates are entered in sydney time
    return datetime.now(ZoneInfo("Australia/Sydney")).date()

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
    date: python_date = Field(default_factory=sydney_today)
    category : str = "Other"
    
    # CR = credit (income), DR = debit (expense)
    type : Literal["CR", "DR"]
    
    # for indexing
    portfolio : str | None = None
    # will become None once commited to global ledger
    event_id : str | None = None
    receipt_id : str | None = None
    person : str | None = None
    settled : bool = False
    # overseas purchase: the original currency amount (e.g. "USD 20.00"), `amount` stays the AUD charged
    alcohol_amount: Decimal = Decimal("0")
    foreign_amount: str | None = None

    def __lt__(self, other : "Transaction"):
        return self.date < other.date
    
    @field_serializer("amount", "gst_amount", "alcohol_amount")
    def serialize_amount(self, amount : Decimal) -> str:
        return str(amount)

    @field_validator("amount", "gst_amount", "alcohol_amount", mode="before")
    @classmethod
    def validate_amount(cls, amount : Any) -> Any:
        return Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    
    # since pydantic doesn't support date serialization
    @field_serializer("date")
    def serialize_date(self, date : python_date) -> datetime:
        return datetime.combine(date, datetime.min.time())

    @field_validator("person", mode="before")
    @classmethod
    def decrypt_person(cls, v: Any) -> Any:
        return decrypt_field(v) if v else v

    @field_serializer("person")
    def encrypt_person(self, v: str | None) -> str | None:
        return encrypt_field(v) if v else v

GrantStatus = Literal["submitting", "submitted", "approved", "rejected"]
GrantKind = Literal["activity_grants", "asset_grants"]

class GrantSubmission(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    # rubric form submission uuid, None while the bot is still submitting it
    uuid: str | None = None
    status: GrantStatus = "submitting"
    submitted_at: datetime | None = None
    submitted_by: int | None = None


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
    agm_form_id: str | None = None
    # reaction check-in message id -> event id (or "agm")
    attendance_messages: dict[str, str] = Field(default_factory=dict)
    # event id (or "agm") -> discord user id -> whether it reached the google form
    reaction_attendance: dict[str, dict[str, bool]] = Field(default_factory=dict)
    rubric_ticket_transactions: dict[str, str] = Field(default_factory=dict)

    # event id to discord event id
    discord_event_id_lookup : dict[str, int] = Field(default_factory=dict)
    # (event or portfolio id) to receipts file id
    receipts_lookup: dict[str, list[str]] = Field(default_factory=dict)
    # receipt to transaction
    receipt_transaction_lookup: dict[str, str] = Field(default_factory=dict)
    # event id to activity photo drive file ids
    event_photos: dict[str, list[str]] = Field(default_factory=dict)
    # event id to marketing image drive file id, used as the activity grant's marketing evidence
    event_marketing: dict[str, str] = Field(default_factory=dict)

    # emails of who can edit/view the form responses
    form_editors: list[str] = Field(default_factory=list)
        
    # TODO: hot swappable providers (rn hardcoded)

    # transactions
    transactions : dict[str, Transaction] = Field(default_factory=dict)
    
    # ledger and portfolio are synced together (excluding transaction related events for portfolios)
        
    ledger_transactions : list[str] = Field(default_factory=list)
    # a portfolio exists if the key exists in this dict
    portfolio_transactions : dict[str, list[str]] = Field(default_factory=dict)
    event_transactions : dict[str, list[str]] = Field(default_factory=dict)
    committed_events: list[str] = Field(default_factory=list)
    # event id -> the Arc activity grant submitted for it, at most one per event
    activity_grants: dict[str, GrantSubmission] = Field(default_factory=dict)
    # transaction id -> the Arc asset grant submitted for that purchase, at most one per purchase
    asset_grants: dict[str, GrantSubmission] = Field(default_factory=dict)

    # portfolio -> discord role pinged for its content request deadlines
    portfolio_roles: dict[str, int] = Field(default_factory=dict)
    # financial year -> expense category -> budgeted amount
    budgets: dict[str, dict[str, str]] = Field(default_factory=dict)

    financial_year: int = Field(default_factory=lambda: sydney_today().year)
    financial_year_end: tuple[int, int] = (12, 31) # month, day
    
    archive_transactions : dict[str, list[str]] = Field(default_factory=dict)
    archive_portfolio_transactions : dict[str, dict[str, list[str]]] = Field(default_factory=dict)
    
    # when the latest transaction is recorded to be over the financial year, archive occurs automatically
    def fy_label(self, d: python_date) -> int:
        end_year = d.year + 1 if (d.month, d.day) > self.financial_year_end else d.year
        return end_year

    def in_books(self, transaction_id: str) -> bool:
        # committed to the ledger or its archive, so culling the event keeps it
        fy_label = self.fy_label(self.transactions[transaction_id].date)
        return transaction_id in self.ledger_transactions or transaction_id in self.archive_transactions.get(str(fy_label), [])

class SocietyDatabase(Collection[SocietyConfig, int]):
    async def cull_archived_transactions(self, oid: int, archive: int, portfolio: str | None) -> bool:
        society = await self.get_by_id(oid)
        if society is None:
            return False
        
        if portfolio is None:
            unset_stage = {
                f"archive_transactions.{archive}" : "",
                f"archive_portfolio_transactions.{archive}" : ""
            }
            
            if str(archive) not in society.archive_transactions:
                return False

            archived = society.archive_transactions[str(archive)]
            for transaction_id in archived:
                unset_stage[f"transactions.{transaction_id}"] = ""

            update: dict[str, Any] = {"$unset": unset_stage}
            # events still list these ids, and looking a culled one up raises KeyError
            stale_events = {event_id for event_id, ids in society.event_transactions.items() if set(ids) & set(archived)}
            if stale_events:
                update["$pull"] = {f"event_transactions.{event_id}": {"$in": archived} for event_id in stale_events}

            await self._col.update_one({"_id": oid}, update)
            
        else:
            if portfolio not in society.archive_portfolio_transactions.get(str(archive), {}):
                return False

            await self._col.update_one(
                {"_id": oid},
                {
                    "$unset" : { f"archive_portfolio_transactions.{archive}.{portfolio}" : "" }
                }
            )
        
        return True
    
    async def add_form_editor(self, oid: int, email: str):
        await self._col.update_one(
            {"_id": oid},
            {
                "$addToSet" : {
                    "form_editors" : email.lower()
                },
                "$setOnInsert" : SocietyConfig(_id=oid).model_dump(by_alias=True, exclude={"form_editors"})
            },
            upsert=True
        )
    
    async def remove_form_editor(self, oid: int, email: str):
        await self._col.update_one(
            {"_id": oid},
            {
                "$pull" : {
                    "form_editors" : email.lower()
                },
                "$setOnInsert" : SocietyConfig(_id=oid).model_dump(by_alias=True, exclude={"form_editors"})
            },
            upsert=True
        )

    async def set_form_id_for_event(self, oid: int, event_id: str, form_id: str):
        await self._col.update_one(
            {"_id": oid},
            {
                "$set" : {
                    f"form_id_lookup.{event_id}" : form_id
                }
            }
        )
    
    async def get_for_checkin(self, oid: int, message_id: int) -> SocietyConfig | None:
        # runs on every ✅ reaction, so skip loading the transactions
        doc = await self._col.find_one(
            {"_id": oid, f"attendance_messages.{message_id}": {"$exists": True}},
            {"attendance_messages": 1, "reaction_attendance": 1, "form_id_lookup": 1, "agm_form_id": 1})
        return SocietyConfig.model_validate(doc) if doc else None

    async def set_rubric_ticket_transaction(self, oid: int, event_id: str, transaction_id: str):
        await self._col.update_one({"_id": oid}, {"$set" : {f"rubric_ticket_transactions.{event_id}" : transaction_id}})

    async def set_agm_form_id(self, oid: int, form_id: str):
        await self._col.update_one({"_id": oid}, {"$set" : {"agm_form_id" : form_id}}, upsert=True)

    async def set_default_form_id(self, oid: int, form_id: str):
        await self._col.update_one(
            {"_id": oid},
            {"$set" : {"default_form_id" : form_id},
             "$setOnInsert" : SocietyConfig(_id=oid).model_dump(by_alias=True, exclude={"default_form_id"})},
            upsert=True)

    async def set_attendance_message(self, oid: int, message_id: int, event_key: str):
        await self._col.update_one({"_id": oid}, {"$set" : {f"attendance_messages.{message_id}" : event_key}})

    async def remove_attendance_messages(self, oid: int, message_ids: list[str]):
        if message_ids:  # mongo rejects an empty $unset
            await self._col.update_one({"_id": oid}, {"$unset": {f"attendance_messages.{m}": "" for m in message_ids}})

    async def record_reaction_attendance(self, oid: int, event_key: str, user_id: int, submitted: bool) -> bool:
        """Returns False if the user already checked in for this event."""
        res = await self._col.update_one(
            {"_id": oid, f"reaction_attendance.{event_key}.{user_id}": {"$exists": False}},
            {"$set" : {f"reaction_attendance.{event_key}.{user_id}" : submitted}})
        return res.modified_count > 0

    @retry_on_conflict
    async def prepare_event(self, oid: int, event_id: str, discord_event_id : int | None) -> SocietyConfig:
        society = await self.get_by_id(oid) or SocietyConfig(_id=oid)
        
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
                
                set_stage : dict[str, Any] = {
                    f"receipts_lookup.{event_id}" : {
                        "$ifNull" : [f"$receipts_lookup.{event_id}", []]
                    },
                    f"event_transactions.{event_id}" : {
                        "$ifNull" : [f"$event_transactions.{event_id}", []]
                    }
                }
                
                if discord_event_id is not None:
                    set_stage[f"discord_event_id_lookup.{event_id}"] = discord_event_id
                else:
                    await self._col.update_one(
                        {
                            "_id" : oid
                        },
                        {
                            "$unset" : {f"discord_event_id_lookup.{event_id}" : ""}
                        },
                        session=session
                    )
                
                await self._col.update_one(
                    {
                        "_id" : oid
                    },
                    [{
                        "$set" : set_stage
                    }],
                    session=session
                )
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return society
    
    @retry_on_conflict
    async def cull_event(self, oid: int, event_id: str) -> SocietyConfig | None:
        society = await self.get_by_id(oid)

        if society is None or event_id not in society.event_transactions:
            return None

        event_transactions = society.event_transactions[event_id]
        
        async with await self._client.start_session() as session:
            session.start_transaction()
            # delete all transactions that aren't in ledger array
            try:                
                set_stage : dict[str, None] = {}
                
                for transaction_id in event_transactions:
                    set_stage[f"transactions.{transaction_id}.receipt_id"] = None
                    set_stage[f"transactions.{transaction_id}.event_id"] = None

                # mongo rejects an empty $set
                if set_stage:
                    await self._col.update_one(
                        { "_id" : oid },
                        {
                            "$set" : set_stage
                        },
                        session=session
                    )
                
                unset_stage = {
                    f"receipts_lookup.{event_id}": "",
                    f"discord_event_id_lookup.{event_id}": "",
                    f"form_id_lookup.{event_id}" : "",
                    f"rubric_ticket_transactions.{event_id}" : "",
                    f"event_transactions.{event_id}" : "",
                    f"reaction_attendance.{event_id}" : "",
                    f"event_photos.{event_id}" : "",
                    f"event_marketing.{event_id}" : "",
                }
                for message_id, key in society.attendance_messages.items():
                    if key == event_id:
                        unset_stage[f"attendance_messages.{message_id}"] = ""
                
                for receipt_id in society.receipts_lookup.get(event_id, []):
                    unset_stage[f"receipt_transaction_lookup.{receipt_id}"] = ""
                                
                # TODO: migrate this to mongodb instead
                for transaction_id in event_transactions:
                    if not society.in_books(transaction_id):
                        unset_stage[f"transactions.{transaction_id}"] = ""
                
                await self._col.update_one(
                    {"_id" : oid},
                    {
                        "$unset" : unset_stage
                    },
                    session=session
                )
                
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return society
    
    async def set_event_marketing(self, oid: int, event_id: str, file_id: str) -> tuple[bool, str | None]:
        """(saved, the replaced file id). Only into a prepared event."""
        before = await self._col.find_one_and_update(
            {"_id": oid, f"event_transactions.{event_id}": {"$exists": True}},
            {"$set": {f"event_marketing.{event_id}": file_id}},
            projection={f"event_marketing.{event_id}": 1}, return_document=ReturnDocument.BEFORE)
        if before is None:
            return False, None
        return True, before.get("event_marketing", {}).get(event_id)

    async def replace_grant_photo(self, oid: int, event_id: str, old: str | None, new: str) -> bool:
        # the grant photo is the event's first photo
        if old is None:
            return await self.add_event_photos(oid, event_id, [new])
        result = await self._col.update_one({"_id": oid, f"event_photos.{event_id}.0": old},
                                            {"$set": {f"event_photos.{event_id}.0": new}})
        return result.matched_count == 1

    async def add_event_photos(self, oid: int, event_id: str, file_ids: list[str]) -> bool:
        # only into a prepared event, so a culled event can't get photos back
        result = await self._col.update_one(
            {"_id": oid, f"event_transactions.{event_id}": {"$exists": True}},
            {"$push": {f"event_photos.{event_id}": {"$each": file_ids}}})
        return result.matched_count == 1

    @retry_on_conflict
    async def add_transaction(self, oid: int, transaction: Transaction, push_to_ledger: bool = False,
                              allow_past_fy: bool = False) -> str | None:
        society = await self.get_by_id(oid) or SocietyConfig(_id=oid)
        
        if transaction.event_id is not None and transaction.event_id not in society.receipts_lookup:
            return f"You need to run `/event prepare {transaction.event_id}` first"
        
        if transaction.portfolio is not None and transaction.portfolio not in society.portfolio_transactions:
            return f"You need to run `/transactions portfolio create {transaction.portfolio}` first"
        
        if transaction.type == "DR" and transaction.receipt_id is None:
           return "Receipt id is required for expense."
       
        if transaction.date > sydney_today():
           return "Transaction date is in the future."
       
        if not allow_past_fy and society.fy_label(transaction.date) < society.financial_year:
           return "Transaction date is before current financial year."
        
        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                # first transaction for this guild, the $push below would otherwise update nothing
                await self._col.update_one({"_id": oid}, {"$setOnInsert": society.model_dump(by_alias=True)},
                                           upsert=True, session=session)
                await self.__check_archive(society, session)

                # __check_archive may have just rolled the fy, so a date in the old fy goes to its archive
                fy = society.fy_label(transaction.date)
                archived = fy < society.fy_label(sydney_today())
                push_stage = {
                     (f"event_transactions.{transaction.event_id}"
                                if transaction.event_id is not None and not push_to_ledger
                                else f"archive_transactions.{fy}" if archived
                                else "ledger_transactions") : transaction.id
                }
                
                if transaction.portfolio is not None and transaction.event_id is None:
                    push_stage[
                        f"archive_portfolio_transactions.{fy}.{transaction.portfolio}" if archived
                        else f"portfolio_transactions.{transaction.portfolio}"] = transaction.id    
                
                await self._col.update_one(
                    {"_id" : oid},
                    {
                        "$push": push_stage
                    },
                    session=session
                )
                                
                # portfolio transactions are to be added when commited to ledger
                
                # receipts are looked up by event id or portfolio
                receipts_key = transaction.event_id or transaction.portfolio
                if transaction.receipt_id is not None:
                    if receipts_key is not None:
                        await self._col.update_one(
                            {"_id" : oid},
                            {
                                "$push": {
                                    f"receipts_lookup.{receipts_key}": transaction.receipt_id
                                }
                            },
                            session=session
                        )
                    await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$set": {
                                f"receipt_transaction_lookup.{transaction.receipt_id}": transaction.id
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

    async def settle_transactions(self, oid: int, transaction_ids: list[str]):
        await self._col.update_one(
            {"_id" : oid},
            {"$set" : {f"transactions.{t}.settled" : True for t in transaction_ids}}
        )

    async def update_transaction(self, oid: int, transaction: Transaction):
        await self.update_transactions(oid, [transaction])

    async def update_transactions(self, oid: int, transactions: list[Transaction]):
        await self._col.update_one(
            {"_id" : oid},
            {"$set" : {f"transactions.{t.id}": t.model_dump(by_alias=True) for t in transactions}}
        )
                    
    @retry_on_conflict
    async def delete_transaction(self, oid: int, transaction_id: str) -> Transaction | None:
        society = await self.get_by_id(oid) or SocietyConfig(_id=oid)
        
        transaction = society.transactions.get(transaction_id)        
        if transaction is None:
            return None
        
        # only current transactions can be deleted here, not archived        
        if society.fy_label(transaction.date) != society.financial_year:
            return None
        
        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                res : UpdateResult
                # a committed event transaction is in the ledger and portfolio lists too
                pull = {"ledger_transactions": transaction.id}
                if transaction.event_id is not None:
                    pull[f"event_transactions.{transaction.event_id}"] = transaction.id
                if transaction.portfolio is not None:
                    pull[f"portfolio_transactions.{transaction.portfolio}"] = transaction.id
                res = await self._col.update_one({"_id" : oid}, {"$pull" : pull}, session=session)

                modified = res.modified_count > 0
                
                if not modified:        
                    logging.warning(f"Event {transaction.event_id} does not exist.")
                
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
                    
                    receipts_key = transaction.event_id or transaction.portfolio
                    res2 = await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$pull" : {
                                f"receipts_lookup.{receipts_key}": transaction.receipt_id
                            }
                        },
                        session=session
                    ) if receipts_key is not None else None
                    if res.modified_count == 0 or (res2 is not None and res2.modified_count == 0):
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
    
    async def mark_event_committed(self, oid: int, event_id: str):
        await self._col.update_one({"_id": oid}, {"$addToSet": {"committed_events": event_id}})

    async def claim_grant(self, oid: int, kind: GrantKind, key: str, user_id: int) -> bool:
        res = await self._col.update_one(
            {"_id": oid, f"{kind}.{key}": {"$exists": False}},
            {"$set": {f"{kind}.{key}": GrantSubmission(submitted_by=user_id).model_dump()}})
        return res.modified_count == 1

    async def set_grant(self, oid: int, kind: GrantKind, key: str, grant: GrantSubmission | None):
        update = ({"$unset": {f"{kind}.{key}": ""}} if grant is None
                  else {"$set": {f"{kind}.{key}": grant.model_dump()}})
        await self._col.update_one({"_id": oid}, update)

    @retry_on_conflict
    async def commit_events_to_ledger(self, oid: int, event_id: str):
        """
        Commits events to ledger,
        assumes event has been prepared.
        """
        society = await self.get_by_id(oid)
        assert society is not None

        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                
                event_transactions = society.event_transactions[event_id]
                
                if len(event_transactions) == 0:
                    await session.abort_transaction()
                    logging.warning(f"Event {event_id} has no transactions")
                    return
                
                await self.__check_archive(society, session)
                # society.financial_year is stale if that just rolled the year
                current_fy = society.fy_label(sydney_today())

                # O(n^2)
                for transaction_id in event_transactions:
                    transaction = society.transactions[transaction_id]
                    transaction_fy = society.fy_label(transaction.date)

                    update_stage = {
                                (
                                    f"archive_transactions.{transaction_fy}"
                                    if transaction_fy != current_fy
                                    else "ledger_transactions"
                                ): transaction_id
                            }
                    if transaction.portfolio is not None:
                        if transaction_fy != current_fy:
                            update_stage[
                                f"archive_portfolio_transactions.{transaction_fy}.{transaction.portfolio}"] = transaction_id
                        else:
                            update_stage[f"portfolio_transactions.{transaction.portfolio}"] = transaction_id

                    await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$addToSet" : update_stage 
                        },
                        session=session
                    )

                    
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
    
    async def set_budget(self, oid: int, year: int, category: str, amount: Decimal | None):
        path = f"budgets.{year}.{category}"
        update = {"$unset": {path: ""}} if amount is None else {"$set": {path: str(amount)}}
        await self._col.update_one({"_id": oid}, update)

    async def set_portfolio_role(self, oid: int, portfolio: str, role_id: int | None):
        path = f"portfolio_roles.{portfolio}"
        update = {"$unset": {path: ""}} if role_id is None else {"$set": {path: role_id}}
        await self._col.update_one({"_id": oid}, update)

    async def create_portfolio(self, oid: int, portfolio: str) -> str | None:
        # it becomes a mongo field name, a dot would nest it and break this whole society's document
        if "." in portfolio or portfolio.startswith("$"):
            return "Portfolio names can't contain `.` or start with `$`"

        society = await self.get_by_id(oid) or SocietyConfig(_id=oid)
                
        if portfolio in society.portfolio_transactions:
            return f"Portfolio {portfolio} already exists"
        
        await self._col.update_one(
            {"_id" : oid},
            {
                "$set" : {
                    f"portfolio_transactions.{portfolio}" : []
                },
                "$setOnInsert" : SocietyConfig(_id=oid).model_dump(by_alias=True, exclude={"portfolio_transactions"})
            },
            upsert=True
        )
        
        return None

    @retry_on_conflict
    async def delete_portfolio(self, oid: int, portfolio: str) -> str | None:
        society = await self.get_by_id(oid) or SocietyConfig(_id=oid)
        
        if portfolio not in society.portfolio_transactions:
            return f"Portfolio {portfolio} does not exist"
        
        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                # mongo rejects an empty $set
                if society.portfolio_transactions[portfolio]:
                    await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$set" : {
                                f"transactions.{transaction_id}.portfolio" : None
                                for transaction_id in society.portfolio_transactions[portfolio]
                            }
                        },
                        session=session
                    )
                
                await self._col.update_one(
                    {"_id" : oid},
                    {
                        "$unset" : {
                            f"portfolio_transactions.{portfolio}": ""
                        }
                    },
                    session=session
                )
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return None
    
    async def __check_archive(self, society: SocietyConfig,
                              session: AsyncIOMotorClientSession):
        # check whether we need to archive
        # assume everything in Australia/Sydney Timezone (dependent on server timezone)
        current_fy = society.fy_label(sydney_today())

        # NOTE: wont work if less than but we restrict new transactions to current year or above
        if current_fy > society.financial_year:
            # NOTE: DOESN'T COVER COMMITING EVENT TRANSACTIONS TO GLBOAL LEDGER
            # NOTE: TO BE DONE IN A DIFFERENT FUNCTION
            
            # racist condition? nah if two adds occur at same time
            # should have same ledger transactions regardless, since this is atomic (cuz of transaction)
            # only if the year hasn't rolled since the read, a stale ledger would wipe what was added after
            rolled = await self._col.update_one(
                {"_id" : society.id, "financial_year": society.financial_year},
                {
                    "$set" : {
                        f"archive_transactions.{society.financial_year}": society.ledger_transactions
                    }
                },
                session=session
            )
            if rolled.matched_count == 0:
                raise StaleSociety


            await self._col.update_one(
                {"_id" : society.id},
                {
                    "$set" : {
                        "financial_year": current_fy

                    }
                },
                session=session
            )
            
            # portfolios
            
            for portfolio, portfolio_transactions in society.portfolio_transactions.items():
                await self._col.update_one(
                    {"_id" : society.id},
                    {
                        "$set" : {
                            f"archive_portfolio_transactions.{society.financial_year}.{portfolio}":
                                portfolio_transactions,
                            f"portfolio_transactions.{portfolio}": []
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
