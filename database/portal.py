from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from .collection import Collection, MongoDate
from .verify import Encrypted, EncryptedUnlessEmpty, decrypt_field, encrypt_field


def short_id() -> str:
    return uuid4().hex[:8]

def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class _Money(BaseModel):
    @field_validator("amount", "cost", "alcohol_amount", mode="before", check_fields=False)
    @classmethod
    def validate_money(cls, v: Any) -> Any:
        return Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @field_serializer("amount", "cost", "alcohol_amount", check_fields=False)
    def serialize_money(self, v: Decimal) -> str:
        return str(v)


class BaseRequest(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    id: str = Field(default_factory=short_id, alias="_id")
    guild_id: int
    submitter_id: int
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


ContentStatus = Literal["SUBMITTED", "ASSIGNED", "IN_PROGRESS", "AWAITING_INFORMATION", "COMPLETED", "CANCELLED"]

class ContentRequest(BaseRequest):
    event_name: str
    start: datetime
    end: datetime | None = None
    location: str
    key_points: str
    deadline: datetime
    banner_required: bool = True
    blurb_required: bool = True
    rubric_required: bool = False
    other_notes: str | None = None
    portfolio: str | None = None
    status: ContentStatus = "SUBMITTED"

    rubric_event_id: str | None = None
    activity_grant_submitted: bool = False
    finished_blurb: str | None = None
    banner_done: bool = False

    channel_id: int | None = None
    message_id: int | None = None
    thread_id: int | None = None
    reminder_stage: int = -1


RoomStatus = Literal["SUBMITTED", "UNDER_REVIEW", "WAITING_ON_INFORMATION", "SUBMITTED_TO_ARC",
                     "APPROVED", "REJECTED", "COMPLETED"]

# arc's form needs these until the booking is submitted, then they can be cleared
BOOKING_CONTACT_FIELDS = ("contact_name", "contact_zid", "contact_phone", "club_position",
                          "safety_officer", "safety_officer_zid", "safety_officer_phone")
CLOSED_ROOM_STATUSES = ["SUBMITTED_TO_ARC", "APPROVED", "REJECTED", "COMPLETED"]

class RoomBooking(BaseRequest):
    event_name: str
    event_type: str
    date: MongoDate
    start_time: str
    end_time: str
    description: str
    max_attendees: int
    external_guests: str | None = None
    preferred_location: str
    room_requirements: str
    assigned_room: str | None = None
    status: RoomStatus = "SUBMITTED"
    submitted_to_arc_at: datetime | None = None

    # answers for arc's booking form, defaulted so bookings made before autofill still load
    contact_name: Encrypted[str | None] = None
    contact_zid: Encrypted[str | None] = None
    contact_phone: Encrypted[str | None] = None
    club_position: Encrypted[str | None] = None
    # None means submitter is the safety officer (older bookings hold "name, zID, phone" here)
    safety_officer: Encrypted[str | None] = None
    safety_officer_zid: Encrypted[str | None] = None
    safety_officer_phone: Encrypted[str | None] = None
    external_guest_count: int | None = None
    other_clubs: str | None = None
    flexible_dates: str | None = None
    repeating: str | None = None
    loud_music: bool = False
    sponsorship: str | None = None
    ticketing: str | None = None
    campus: str | None = None
    arc_submission_uuid: str | None = None


PrintStatus = Literal["PENDING_APPROVAL", "PENDING_ARC_SUBMISSION", "SUBMITTED", "READY_FOR_PICKUP", "REJECTED"]

class PrintRequest(BaseRequest, _Money):
    file_name: str
    file_message_url: str | None = None
    pickup_at: datetime
    quantity: int
    pages: int
    paper_size: Literal["A4", "A3"]
    sided: Literal["SINGLE", "DOUBLE"]
    colour: Literal["BW", "COLOUR"]
    details: str | None = None
    cost: Decimal
    status: PrintStatus = "PENDING_APPROVAL"
    decided_by: int | None = None
    arc_submission_uuid: str | None = None


ClaimStatus = Literal["PENDING_APPROVAL", "REIMBURSEMENT_PENDING", "REIMBURSED", "REJECTED"]

class Claim(BaseRequest, _Money):
    amount: Decimal
    # from the claimer's saved bank details, kept here so it survives them being deleted
    claimant_name: EncryptedUnlessEmpty[str] = ""
    supplier: str
    description: str
    expense_date: MongoDate
    category: str
    event_id: str | None = None
    portfolio: str | None = None
    # google drive file id, becomes the transaction's receipt once paid
    receipt_id: str
    alcohol_amount: Decimal = Decimal("0")
    foreign_amount: str | None = None
    status: ClaimStatus = "REIMBURSEMENT_PENDING"
    transaction_id: str | None = None
    decided_by: int | None = None


class RequestDatabase[T: BaseRequest](Collection[T, str]):
    async def list(self, guild_id: int, statuses: list[str] | None = None,
                   submitter_id: int | None = None, limit: int | None = None) -> list[T]:
        query: dict[str, Any] = {"guild_id": guild_id}
        if statuses is not None:
            query["status"] = {"$in": statuses}
        if submitter_id is not None:
            query["submitter_id"] = submitter_id
        cursor = self._col.find(query).sort("created_at", -1)
        docs = await cursor.to_list(length=limit)
        return [self._model.model_validate(doc) for doc in docs]

    async def fields(self, guild_id: int, fields: tuple[str, ...], submitter_id: int | None = None,
                     limit: int | None = None) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"guild_id": guild_id}
        if submitter_id is not None:
            query["submitter_id"] = submitter_id
        return await self._col.find(query, dict.fromkeys(fields, 1)).sort("created_at", -1).to_list(length=limit)

    async def get(self, guild_id: int, request_id: str) -> T | None:
        doc = await self._col.find_one({"_id": request_id, "guild_id": guild_id})
        return self._model.model_validate(doc) if doc else None

    async def set_fields(self, guild_id: int, request_id: str, fields: dict[str, Any],
                         from_statuses: list[str] | None = None) -> T | None:
        # from_statuses makes the status check and write atomic
        query: dict[str, Any] = {"_id": request_id, "guild_id": guild_id}
        if from_statuses is not None:
            query["status"] = {"$in": from_statuses}
        doc = await self._col.find_one_and_update(
            query, {"$set": {**fields, "updated_at": utcnow()}}, return_document=True)
        return self._model.model_validate(doc) if doc else None

    async def delete(self, guild_id: int, request_id: str, status: str | None = None) -> bool:
        query: dict[str, Any] = {"_id": request_id, "guild_id": guild_id}
        if status is not None:  # only if it hasnt moved on since it was read
            query["status"] = status
        res = await self._col.delete_one(query)
        return res.deleted_count > 0

    async def clear_fields(self, submitter_id: int, statuses: list[str], fields: tuple[str, ...]) -> None:
        # every guild, saved details follow the person across servers
        await self._col.update_many({"submitter_id": submitter_id, "status": {"$in": statuses}},
                                    {"$set": dict.fromkeys(fields)})


class BankAccount(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    # discord user id, a member's details follow them across servers
    id: int = Field(alias="_id")
    full_name: Encrypted[str | None] = None
    account_name: Encrypted[str | None] = None
    bsb: Encrypted[str | None] = None
    account_number: Encrypted[str | None] = None
    pay_id: Encrypted[str | None] = None
    zid: Encrypted[str | None] = None
    phone: Encrypted[str | None] = None
    position: Encrypted[str | None] = None

    @model_validator(mode="after")
    def default_full_name(self) -> "BankAccount":
        # saved before the two were separate, account name was their name
        if self.full_name is None:
            self.full_name = self.account_name
        return self


class ExecDetails(BaseModel):
    """Contact details an exec puts on Arc forms, saved by the exec themselves."""
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    # discord user id, follows the person across servers like bank details
    id: int = Field(alias="_id")
    full_name: Encrypted[str]
    zid: Encrypted[str]  # "z1234567"
    phone: Encrypted[str]
    # the one position saved before they were per server, removed next time the exec saves
    position: Encrypted[str | None] = None
    # guild id to their position in that society
    positions: dict[str, str] = Field(default_factory=dict)

    @property
    def email(self) -> str:
        return f"{self.zid}@ad.unsw.edu.au"

    def position_in(self, guild_id: int) -> str | None:
        return self.positions.get(str(guild_id), self.position)

    @field_validator("positions", mode="before")
    @classmethod
    def decrypt_positions(cls, v: dict[str, str]) -> dict[str, str]:
        return {guild_id: decrypt_field(position) for guild_id, position in v.items()}

    @field_serializer("positions")
    def encrypt_positions(self, v: dict[str, str]) -> dict[str, str]:
        return {guild_id: encrypt_field(position) for guild_id, position in v.items()}


class ExecDetailsDatabase(Collection[ExecDetails, int]):
    async def save(self, details: ExecDetails, guild_id: int, position: str):
        # sets one key so saving in one server cant overwrite another server's position
        fields = details.model_dump(exclude={"id", "position", "positions"})
        await self._col.update_one({"_id": details.id}, {
            "$set": {**fields, f"positions.{guild_id}": encrypt_field(position)},
            "$unset": {"position": ""},
        }, upsert=True)


class AuditEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    id: str = Field(default_factory=lambda: uuid4().hex, alias="_id")
    guild_id: int
    user_id: int
    action: Literal["CREATE", "UPDATE", "DELETE", "APPROVE", "REJECT", "STATUS_CHANGE"]
    entity_type: str
    entity_id: str
    details: str = ""
    at: datetime = Field(default_factory=utcnow)

class AuditDatabase(Collection[AuditEntry, str]):
    async def recent(self, guild_id: int, limit: int = 200) -> list[AuditEntry]:
        docs = await self._col.find({"guild_id": guild_id}).sort("at", -1).to_list(length=limit)
        return [AuditEntry.model_validate(doc) for doc in docs]


PolicyKind = Literal["TREASURY", "PRINTING", "ROOM_BOOKING", "CONTENT"]

class AhegsEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Literal["EXECUTIVE", "SUBCOMMITTEE"]
    position: str
    start: MongoDate
    end: MongoDate
    hours_adjustment: float = 0
    included: bool = True

class AhegsMeeting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(default_factory=short_id)
    title: str
    date: MongoDate
    hours: float
    attendee_ids: list[int] = Field(default_factory=list)


class PortalConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    # guild id
    id: int = Field(alias="_id")

    exec_channel_id: int | None = None
    events_channel_id: int | None = None
    # pinged on new content requests, and for reminders when the portfolio has no role
    events_role_id: int | None = None
    reminders: bool = True

    policies: dict[str, list[str]] = Field(default_factory=dict)

    # year to discord user id to entry
    ahegs: dict[str, dict[str, AhegsEntry]] = Field(default_factory=dict)
    # year to meetings
    ahegs_meetings: dict[str, list[AhegsMeeting]] = Field(default_factory=dict)


class PortalDatabase(Collection[PortalConfig]):
    async def push(self, oid: int, path: str, value: Any):
        await self.upsert_fields(oid, {path: value}, "$push")

    async def pull(self, oid: int, path: str, match: dict[str, Any]) -> bool:
        res = await self._col.update_one({"_id": oid}, {"$pull": {path: match}})
        return res.modified_count > 0

    async def set_ahegs_entry(self, oid: int, year: int, user_id: int, entry: AhegsEntry):
        await self.upsert_fields(oid, {f"ahegs.{year}.{user_id}": entry.model_dump()})

    async def delete_ahegs_entry(self, oid: int, year: int, user_id: int) -> bool:
        res = await self._col.update_one({"_id": oid}, {"$unset": {f"ahegs.{year}.{user_id}": ""}})
        return res.modified_count > 0
