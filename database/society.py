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
from motor.motor_asyncio import AsyncIOMotorClientSession

from .collection import Collection, MongoDate
from .verify import EncryptedUnlessEmpty

from typing import Literal, Any, Callable, Coroutine

from datetime import (date as python_date, datetime, timedelta, timezone)
from functools import wraps
from zoneinfo import ZoneInfo
from uuid import uuid4

import asyncio
import logging
import random

MAX_TRANSACTION_ATTEMPTS = 20


class StaleSociety(Exception):
    """society was read before another write changed it, so start again"""


def retry_on_conflict[**P, R](method: Callable[P, Coroutine[Any, Any, R]]) -> Callable[P, Coroutine[Any, Any, R]]:
    # NOTE: a society is one doc, so two transactions at once collide and mongo aborts one
    # whole method gets rerun so it reads the society again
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
    # NOTE: server clock may be utc (docker), dates are entered in sydney time
    return datetime.now(ZoneInfo("Australia/Sydney")).date()

# arc takes activity grants up to 30 days after an event ends, asset grants up to 30 days after purchase
GRANT_WINDOW = timedelta(days=30)


def receipt_still_useful(purchased: python_date) -> bool:
    # past the asset grant window nothing needs the receipt so its not kept
    return sydney_today() - purchased <= GRANT_WINDOW


def prepare_first(event_id: str) -> str:
    return f"run `/event prepare {event_id}` first"


def portfolio_first(name: str) -> str:
    return f"run `/transactions portfolio create {name}` first"


def stale_event(event_id: str) -> str:
    return (f"event {event_id} is past its 30-day activity grant deadline and is locked (no transactions, check-ins "
            f"or grant). run `/event commit {event_id}` (culls it after) or `/event cull {event_id}`")


EDIT_OWNED_ELSEWHERE = {"id", "settled", "event_id", "receipt_id", "portfolio"}


class Transaction(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)
    id: str = Field(default_factory=lambda: str(uuid4()), alias="_id")
    
    # decimal to avoid floating point errors
    amount: Decimal = Decimal("0")
    gst_amount: Decimal = Decimal("0")
    description: str = "No description"
    date: MongoDate = Field(default_factory=sydney_today)
    category : str = "Other"
    
    # CR = credit (income), DR = debit (expense)
    type : Literal["CR", "DR"]
    
    # for indexing
    portfolio : str | None = None
    # will become None once commited to global ledger
    event_id : str | None = None
    receipt_id : str | None = None
    person : EncryptedUnlessEmpty[str | None] = None
    settled : bool = False
    # overseas purchase, the original currency amount (e.g. "USD 20.00"), `amount` stays the AUD charged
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
    # unused since the AGM became a prepared event, kept so docs that still have it load
    agm_form_id: str | None = None
    # event ids /event prepare marked as the AGM
    agm_events: list[str] = Field(default_factory=list)
    # check in message id to event id
    attendance_messages: dict[str, str] = Field(default_factory=dict)
    # event id to discord user id to whether it reached the google form
    reaction_attendance: dict[str, dict[str, bool]] = Field(default_factory=dict)
    # event id to discord user id to when they checked in (utc)
    checkin_times: dict[str, dict[str, datetime]] = Field(default_factory=dict)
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
    # event ids that need a risk assessment, and the attached one's drive file id
    risk_events: list[str] = Field(default_factory=list)
    event_risk: dict[str, str] = Field(default_factory=dict)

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
    # event id to when it ends (utc), its activity grant deadline is GRANT_WINDOW after
    event_ends: dict[str, datetime] = Field(default_factory=dict)
    # event id to the arc activity grant submitted for it, at most one per event
    activity_grants: dict[str, GrantSubmission] = Field(default_factory=dict)
    # transaction id to the arc asset grant submitted for that purchase, at most one per purchase
    asset_grants: dict[str, GrantSubmission] = Field(default_factory=dict)

    # portfolio to discord role pinged for its content request deadlines
    portfolio_roles: dict[str, int] = Field(default_factory=dict)
    # financial year to expense category to budgeted amount
    budgets: dict[str, dict[str, str]] = Field(default_factory=dict)

    financial_year: int = Field(default_factory=lambda: sydney_today().year)
    financial_year_end: tuple[int, int] = (12, 31) # month, day
    
    archive_transactions : dict[str, list[str]] = Field(default_factory=dict)
    archive_portfolio_transactions : dict[str, dict[str, list[str]]] = Field(default_factory=dict)
    
    # when the latest transaction is recorded to be over the financial year, archive occurs automatically
    def fy_label(self, d: python_date) -> int:
        end_year = d.year + 1 if (d.month, d.day) > self.financial_year_end else d.year
        return end_year

    def grant_deadline(self, event_id: str) -> datetime | None:
        if (end := self.event_ends.get(event_id)) is None:
            return None  # prepared before end times were kept
        return (end if end.tzinfo else end.replace(tzinfo=timezone.utc)) + GRANT_WINDOW

    def is_stale(self, event_id: str) -> bool:
        """Prepared, not committed, and past its activity grant deadline."""
        deadline = self.grant_deadline(event_id)
        return (event_id in self.event_transactions and event_id not in self.committed_events
                and deadline is not None and datetime.now(timezone.utc) > deadline)

    def in_books(self, transaction_id: str) -> bool:
        # committed to the ledger or its archive, so culling the event keeps it
        fy_label = self.fy_label(self.transactions[transaction_id].date)
        return transaction_id in self.ledger_transactions or transaction_id in self.archive_transactions.get(str(fy_label), [])

class SocietyDatabase(Collection[SocietyConfig, int]):
    async def get_settings(self, oid: int) -> SocietyConfig | None:
        # WARNING: never save what this returns w/ update_by_id, that would wipe the transactions
        doc = await self._col.find_one({"_id": oid}, {"transactions": 0})
        return SocietyConfig.model_validate(doc) if doc else None

    async def cull_archived_transactions(self, oid: int, archive: int, portfolio: str | None) -> list[str] | None:
        """receipt file ids the caller should delete, None if the archive wasnt found"""
        society = await self.get_by_id(oid)
        if society is None:
            return None

        if portfolio is None:
            unset_stage = {
                f"archive_transactions.{archive}" : "",
                f"archive_portfolio_transactions.{archive}" : ""
            }

            if str(archive) not in society.archive_transactions:
                return None

            archived = society.archive_transactions[str(archive)]
            receipts: dict[str | None, list[str]] = {}  # receipts_lookup key -> receipt ids
            for transaction_id in archived:
                unset_stage[f"transactions.{transaction_id}"] = ""
                if (t := society.transactions.get(transaction_id)) is not None and t.receipt_id is not None:
                    unset_stage[f"receipt_transaction_lookup.{t.receipt_id}"] = ""
                    receipts.setdefault(t.event_id or t.portfolio, []).append(t.receipt_id)

            update: dict[str, Any] = {"$unset": unset_stage}
            # events still list these ids, looking up a culled one raises KeyError
            stale_events = {event_id for event_id, ids in society.event_transactions.items() if set(ids) & set(archived)}
            pull: dict[str, Any] = {f"event_transactions.{event_id}": {"$in": archived} for event_id in stale_events}
            pull |= {f"receipts_lookup.{key}": {"$in": ids} for key, ids in receipts.items() if key is not None}
            if pull:
                update["$pull"] = pull

            await self._col.update_one({"_id": oid}, update)
            return [r for ids in receipts.values() for r in ids]

        if portfolio not in society.archive_portfolio_transactions.get(str(archive), {}):
            return None

        # only the grouping goes, the transactions stay in the archive
        await self._col.update_one(
            {"_id": oid},
            {
                "$unset" : { f"archive_portfolio_transactions.{archive}.{portfolio}" : "" }
            }
        )
        return []
    
    async def add_form_editor(self, oid: int, email: str):
        await self.upsert_fields(oid, {"form_editors": email.lower()}, "$addToSet")

    async def remove_form_editor(self, oid: int, email: str):
        await self.upsert_fields(oid, {"form_editors": email.lower()}, "$pull")

    async def set_form_id_for_event(self, oid: int, event_id: str, form_id: str, reset_checkins: bool = False):
        # NOTE: check ins that reached the old form go with it, False makes exports rebuild them
        # done in the same write so a press during the swap cant slip through
        set_stage: dict[str, Any] = {f"form_id_lookup.{event_id}": {"$literal": form_id}}
        if reset_checkins:
            set_stage[f"reaction_attendance.{event_id}"] = {"$arrayToObject": {"$map": {
                "input": {"$objectToArray": {"$ifNull": [f"$reaction_attendance.{event_id}", {}]}},
                "in": {"k": "$$this.k", "v": {"$literal": False}}}}}
        await self._col.update_one({"_id": oid}, [{"$set": set_stage}])
    
    async def get_for_checkin(self, oid: int, message_id: int) -> SocietyConfig | None:
        # runs every check in press so skip loading the transactions
        doc = await self._col.find_one(
            {"_id": oid, f"attendance_messages.{message_id}": {"$exists": True}},
            {"attendance_messages": 1, "reaction_attendance": 1, "form_id_lookup": 1})
        return SocietyConfig.model_validate(doc) if doc else None

    async def set_rubric_ticket_transaction(self, oid: int, event_id: str, transaction_id: str,
                                            previous: str | None = None) -> bool:
        """Claims the event's ticket income slot, False if another sync changed it since `previous` was read."""
        # previous since a deleted ticket transaction leaves its id behind, None matches a missing slot
        result = await self._col.update_one(
            {"_id": oid, f"rubric_ticket_transactions.{event_id}": previous},
            {"$set": {f"rubric_ticket_transactions.{event_id}": transaction_id}})
        return result.modified_count > 0

    async def unset_rubric_ticket_transaction(self, oid: int, event_id: str):
        await self._col.update_one({"_id": oid}, {"$unset": {f"rubric_ticket_transactions.{event_id}": ""}})

    async def set_agm(self, oid: int, event_id: str, agm: bool):
        await self._col.update_one({"_id": oid}, {"$addToSet" if agm else "$pull": {"agm_events": event_id}})

    async def set_event_end(self, oid: int, event_id: str, end: datetime):
        await self._col.update_one({"_id": oid}, {"$set": {f"event_ends.{event_id}": end}})

    async def drop_receipt(self, oid: int, transaction: Transaction):
        """Forgets a transaction's receipt (the file is deleted by the caller)."""
        if transaction.receipt_id is None:
            return
        update: dict[str, Any] = {"$set": {f"transactions.{transaction.id}.receipt_id": None},
                                  "$unset": {f"receipt_transaction_lookup.{transaction.receipt_id}": ""}}
        if (key := transaction.event_id or transaction.portfolio) is not None:
            update["$pull"] = {f"receipts_lookup.{key}": transaction.receipt_id}
        await self._col.update_one({"_id": oid, f"transactions.{transaction.id}": {"$exists": True}}, update)

    async def set_default_form_id(self, oid: int, form_id: str):
        await self.upsert_fields(oid, {"default_form_id": form_id})
    async def set_attendance_message(self, oid: int, message_id: int, event_key: str):
        await self._col.update_one({"_id": oid}, {"$set" : {f"attendance_messages.{message_id}" : event_key}})

    async def remove_attendance_messages(self, oid: int, message_ids: list[str]):
        if message_ids:  # mongo rejects an empty $unset
            await self._col.update_one({"_id": oid}, {"$unset": {f"attendance_messages.{m}": "" for m in message_ids}})

    async def record_reaction_attendance(self, oid: int, event_key: str, user_id: int, submitted: bool) -> bool:
        """Returns False if the user already checked in for this event."""
        res = await self._col.update_one(
            {"_id": oid, f"reaction_attendance.{event_key}.{user_id}": {"$exists": False}},
            {"$set" : {f"reaction_attendance.{event_key}.{user_id}" : submitted,
                       f"checkin_times.{event_key}.{user_id}": datetime.now(timezone.utc)}})
        return res.modified_count > 0

    async def mark_reaction_submitted(self, oid: int, event_key: str, user_id: int):
        await self._col.update_one({"_id": oid}, {"$set": {f"reaction_attendance.{event_key}.{user_id}": True}})

    @retry_on_conflict
    async def prepare_event(self, oid: int, event_id: str, discord_event_id : int | None) -> SocietyConfig:
        society = await self.get_settings(oid) or SocietyConfig(_id=oid)

        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                # create new config if doesnt exist
                await self._col.update_one(
                    {"_id" : oid},
                    { "$setOnInsert": SocietyConfig(_id=oid).model_dump(by_alias=True) },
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
                    f"checkin_times.{event_id}" : "",
                    f"event_photos.{event_id}" : "",
                    f"event_marketing.{event_id}" : "",
                    f"event_risk.{event_id}" : "",
                    f"event_ends.{event_id}" : "",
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
                        "$unset" : unset_stage,
                        "$pull" : {"agm_events": event_id, "risk_events": event_id}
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
        return await self.__set_event_file(oid, "event_marketing", event_id, file_id)

    async def set_event_risk(self, oid: int, event_id: str, file_id: str) -> tuple[bool, str | None]:
        """(saved, the replaced file id). Only into a prepared event."""
        return await self.__set_event_file(oid, "event_risk", event_id, file_id)

    async def __set_event_file(self, oid: int, field: str, event_id: str, file_id: str) -> tuple[bool, str | None]:
        before = await self._col.find_one_and_update(
            {"_id": oid, f"event_transactions.{event_id}": {"$exists": True}},
            {"$set": {f"{field}.{event_id}": file_id}},
            projection={f"{field}.{event_id}": 1}, return_document=ReturnDocument.BEFORE)
        if before is None:
            return False, None
        return True, before.get(field, {}).get(event_id)

    async def set_risk_needed(self, oid: int, event_id: str, needed: bool):
        await self._col.update_one({"_id": oid}, {"$addToSet" if needed else "$pull": {"risk_events": event_id}})

    async def set_event_photo(self, oid: int, event_id: str, file_id: str) -> tuple[bool, list[str]]:
        """(saved, replaced file ids). event keeps one activity photo, only a prepared event takes one"""
        before = await self._col.find_one_and_update(
            {"_id": oid, f"event_transactions.{event_id}": {"$exists": True}},
            {"$set": {f"event_photos.{event_id}": [file_id]}},
            projection={f"event_photos.{event_id}": 1}, return_document=ReturnDocument.BEFORE)
        if before is None:
            return False, []
        return True, before.get("event_photos", {}).get(event_id, [])

    async def add_event_photo(self, oid: int, event_id: str, file_id: str) -> bool:
        # only into a prepared event so a culled event cant get photos back
        result = await self._col.update_one(
            {"_id": oid, f"event_transactions.{event_id}": {"$exists": True}},
            {"$push": {f"event_photos.{event_id}": file_id}})
        return result.matched_count == 1

    @retry_on_conflict
    async def add_transaction(self, oid: int, transaction: Transaction, allow_past_fy: bool = False, needs_receipt: bool = True,
                              allow_stale: bool = False) -> str | None:
        """allow_stale is for the ticket sync while committing a stale event, money is real either way"""
        stored = await self.get_settings(oid)
        society = stored or SocietyConfig(_id=oid)

        if transaction.event_id is not None and transaction.event_id not in society.receipts_lookup:
            return prepare_first(transaction.event_id)

        if transaction.event_id is not None and not allow_stale and society.is_stale(transaction.event_id):
            return stale_event(transaction.event_id)
        
        if transaction.portfolio is not None and transaction.portfolio not in society.portfolio_transactions:
            return portfolio_first(transaction.portfolio)
        
        # imported spreadsheets have no receipt files
        if needs_receipt and transaction.type == "DR" and transaction.receipt_id is None:
           return "expenses need a receipt"
       
        if transaction.date > sydney_today():
           return "that date is in the future"
       
        if not allow_past_fy and society.fy_label(transaction.date) < society.financial_year:
           return "that date is before this financial year"
        
        if stored is None:
            # first transaction for this guild, otherwise the update below matches nothing
            await self._col.update_one({"_id": oid}, {"$setOnInsert": society.model_dump(by_alias=True)}, upsert=True)

        # fy rolls when this is written, so a date in the old fy goes to its archive
        fy = society.fy_label(transaction.date)
        archived = fy < society.fy_label(sydney_today())
        push_stage = {
             (f"event_transactions.{transaction.event_id}"
                        if transaction.event_id is not None
                        else f"archive_transactions.{fy}" if archived
                        else "ledger_transactions") : transaction.id
        }
        # portfolio transactions are to be added when commited to ledger
        if transaction.portfolio is not None and transaction.event_id is None:
            push_stage[
                f"archive_portfolio_transactions.{fy}.{transaction.portfolio}" if archived
                else f"portfolio_transactions.{transaction.portfolio}"] = transaction.id

        set_stage: dict[str, Any] = {f"transactions.{transaction.id}": transaction.model_dump(by_alias=True)}
        # receipts are looked up by event id or portfolio
        receipts_key = transaction.event_id or transaction.portfolio
        if transaction.receipt_id is not None:
            if receipts_key is not None:
                push_stage[f"receipts_lookup.{receipts_key}"] = transaction.receipt_id
            set_stage[f"receipt_transaction_lookup.{transaction.receipt_id}"] = transaction.id

        # checks above read the society outside this write, so a cull since then must not be undone
        query: dict[str, Any] = {"_id": oid}
        if transaction.event_id is not None:
            query[f"receipts_lookup.{transaction.event_id}"] = {"$exists": True}
        if transaction.portfolio is not None:
            query[f"portfolio_transactions.{transaction.portfolio}"] = {"$exists": True}

        # one update on one doc is already atomic, transaction only needed to roll the fy w/ it
        update = {"$push": push_stage, "$set": set_stage}
        if society.fy_label(sydney_today()) <= society.financial_year:
            if (await self._col.update_one(query, update)).matched_count == 0:
                raise StaleSociety
            return None

        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                await self.__check_archive(society, session)
                if (await self._col.update_one(query, update, session=session)).matched_count == 0:
                    raise StaleSociety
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

    async def update_transactions(self, oid: int, transactions: list[Transaction]) -> bool:
        """Saves edited fields, False (nothing saved) if any of them was deleted meanwhile."""
        # leave out what other commands own (settle, cull, receipts), an edit form may have been open for mins
        result = await self._col.update_one(
            {"_id" : oid, **{f"transactions.{t.id}": {"$exists": True} for t in transactions}},
            {"$set" : {f"transactions.{t.id}.{k}": v for t in transactions
                       for k, v in t.model_dump(exclude=EDIT_OWNED_ELSEWHERE).items()}}
        )
        return result.matched_count == 1
                    
    async def delete_transaction(self, oid: int, transaction_id: str) -> Transaction | None:
        doc = await self._col.find_one({"_id": oid}, {f"transactions.{transaction_id}": 1, "financial_year": 1,
                                                      "financial_year_end": 1})
        society = SocietyConfig.model_validate(doc) if doc else SocietyConfig(_id=oid)

        transaction = society.transactions.get(transaction_id)
        if transaction is None:
            return None

        # only current transactions can be deleted here, not archived
        if society.fy_label(transaction.date) != society.financial_year:
            return None

        # a committed event transaction is in the ledger and portfolio lists too
        pull = {"ledger_transactions": transaction.id}
        if transaction.event_id is not None:
            pull[f"event_transactions.{transaction.event_id}"] = transaction.id
        if transaction.portfolio is not None:
            pull[f"portfolio_transactions.{transaction.portfolio}"] = transaction.id
        unset = {f"transactions.{transaction_id}": ""}
        if transaction.receipt_id is not None:
            unset[f"receipt_transaction_lookup.{transaction.receipt_id}"] = ""
            if (receipts_key := transaction.event_id or transaction.portfolio) is not None:
                pull[f"receipts_lookup.{receipts_key}"] = transaction.receipt_id
        await self._col.update_one({"_id": oid}, {"$pull": pull, "$unset": unset})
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

                add: dict[str, list[str]] = {}
                for transaction_id in event_transactions:
                    transaction = society.transactions[transaction_id]
                    transaction_fy = society.fy_label(transaction.date)
                    old_fy = transaction_fy != current_fy
                    add.setdefault(f"archive_transactions.{transaction_fy}" if old_fy else "ledger_transactions",
                                   []).append(transaction_id)
                    if transaction.portfolio is not None:
                        add.setdefault(f"archive_portfolio_transactions.{transaction_fy}.{transaction.portfolio}" if old_fy
                                       else f"portfolio_transactions.{transaction.portfolio}", []).append(transaction_id)

                await self._col.update_one(
                    {"_id" : oid},
                    {"$addToSet": {path: {"$each": ids} for path, ids in add.items()}},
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
        # NOTE: becomes a mongo field name, a dot would nest it and break the whole society doc
        if "." in portfolio or portfolio.startswith("$"):
            return "portfolio names can't have `.` in them or start with `$`"

        society = await self.get_settings(oid) or SocietyConfig(_id=oid)
                
        if portfolio in society.portfolio_transactions:
            return f"portfolio {portfolio} already exists"
        
        await self.upsert_fields(oid, {f"portfolio_transactions.{portfolio}": []})
        
        return None

    @retry_on_conflict
    async def delete_portfolio(self, oid: int, portfolio: str) -> str | None:
        society = await self.get_by_id(oid) or SocietyConfig(_id=oid)

        if portfolio not in society.portfolio_transactions:
            return f"portfolio {portfolio} doesn't exist"
        # NOTE: uncommitted event ones too, otherwise committing the event adds the portfolio back
        # archived ones keep theirs, the archive still groups them
        transaction_ids = set(society.portfolio_transactions[portfolio]) | {
            tid for tid, t in society.transactions.items() if t.portfolio == portfolio and not society.in_books(tid)}

        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                # mongo rejects an empty $set
                if transaction_ids:
                    await self._col.update_one(
                        {"_id" : oid},
                        {
                            "$set" : {
                                f"transactions.{transaction_id}.portfolio" : None
                                for transaction_id in transaction_ids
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
            # one write guarded on the old year so a stale ledger cant wipe what was added after a roll
            fy = society.financial_year
            rolled = await self._col.update_one(
                {"_id" : society.id, "financial_year": fy},
                {
                    "$set" : {
                        f"archive_transactions.{fy}": society.ledger_transactions,
                        "financial_year": current_fy,
                        "ledger_transactions": [],
                        **{f"archive_portfolio_transactions.{fy}.{p}": t
                           for p, t in society.portfolio_transactions.items()},
                        **{f"portfolio_transactions.{p}": [] for p in society.portfolio_transactions},
                    }
                },
                session=session
            )
            if rolled.matched_count == 0:
                raise StaleSociety
