import asyncio
import base64
import contextlib
import html
import aiohttp
import json

from dataclasses import dataclass
from datetime import datetime
from collections.abc import Mapping
from typing import cast, Any
from uuid import uuid4
from dateutil import parser
from zoneinfo import ZoneInfo

import re
from decimal import Decimal, InvalidOperation

import logging

from database import database

API_BASE = "https://api.hellorubric.com/"
MEMBERSHIPS_OVERVIEW_ENDPOINT = "https://appserver.getqpay.com:9090/AppServerFive/getMembershipsOverview"
MEMBERSHIPS_LIST_ENDPOINT = "getSocietyPortalMembershipList"
EVENTS_SUMMARY_ENDPOINT = "getSocietyPortalTicketingHomePage"
RECURRING_EVENTS_ENDPOINT = "getRecurringEventsBySeriesId"
EVENT_ENDPOINT = "https://appserver.getqpay.com:9090/AppServerSwapnil/event/details"
TICKET_LIST_ENDPOINT = "getSocietyPortalEventTicketList"

class RubricAPIError(Exception):
    pass

class RubricUnreachable(RubricAPIError):
    pass

class RubricMaybeSaved(RubricUnreachable):
    # NOTE: outage after submitFormResponse went out, it might be on rubric already
    pass

def event_id_problem(e: Exception) -> str:
    # outage shouldnt look like a mistyped id
    return str(e) if isinstance(e, RubricUnreachable) else "Invalid event id."

# made here so a stalled call doesnt leave "thinking" up for aiohttp's default 5 mins
TIMEOUT = aiohttp.ClientTimeout(total=30)
UPLOAD_TIMEOUT = aiohttp.ClientTimeout(total=120)
NETWORK_ERRORS = (aiohttp.ClientError, asyncio.TimeoutError)

async def __api_fetch(session_id: str, society_id: str, endpoint: str, data: dict[str, Any] = {}) -> dict[str, Any]:
    if not society_id:
        raise RubricAPIError("Rubric society id is not set, run `/rubric setup` again")

    details = {
        "sessionid": session_id,
        "societyID": society_id,
        **data
    }

    req_data = {
        "details": json.dumps(details),
        "endpoint": endpoint
    }

    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            async with session.post(API_BASE, data=req_data,
                                    headers={"Content-Type": "application/x-www-form-urlencoded"}) as resp:
                if resp.status != 200:
                    raise RubricAPIError(f"Error fetching {endpoint}: {resp.status}")
                data = await resp.json()
    except (*NETWORK_ERRORS, ValueError) as e:  # ValueError is a reply that isnt json
        raise RubricUnreachable("Couldn't reach Rubric, try again later.") from e

    if not data.get("success"):
        error = data.get("usererror") or data.get("error", "No Error Provided")
        raise RubricAPIError(f"Error fetching {endpoint}: unsuccessful, received error: {error}")
    return data

async def fetch_membership_count(session_id: str, society_id: str) -> str:
    data = await __api_fetch(session_id, society_id, MEMBERSHIPS_OVERVIEW_ENDPOINT)

    logging.debug(f"fetched membership count: {data=}")
    active_members = str(data["activemembers"])  # undocumented whether its a string or a number
    return active_members

async def fetch_membership_url(session_id: str, society_id: str) -> str | None:
    data = await __api_fetch(session_id, society_id, MEMBERSHIPS_OVERVIEW_ENDPOINT)
    url = data.get("membershipurl")
    if not url:
        return None
    return url if url.startswith("http") else f"https://{url}"

@dataclass
class RubricMembership:
    sort_index: int # used as id to sort?
    created : str
    phone_number: str
    is_valid: bool
    membership_id: str
    price_paid: str
    pending_approval: str
    membership_type: str
    # refund text omitted, same value

    # for some reason theres two payment method
    # attributes (paymentMethod and paymentmethod)
    payment_method: str
    responses: dict[str, str]
    full_name: str
    updated: str
    membership_user_id: int
    manual_approval_required: bool
    email: str

async def fetch_memberships(session_id: str, society_id: str, view_filter: str | None = None) -> list[RubricMembership]:
    """view_filter: "active", "expired" or "pending" (Rubric's default when None)."""
    data = await __api_fetch(session_id, society_id, MEMBERSHIPS_LIST_ENDPOINT,
                             {"viewFilter": view_filter} if view_filter else {})
    
    return [
        RubricMembership(
            sort_index=membership["sortindex"],
            created=membership["created"],
            phone_number=membership["phonenumber"],
            is_valid=membership["isvalid"],
            membership_id=membership["membershipid"],
            price_paid=membership["pricepaid"],
            pending_approval=membership["pendingApproval"],
            membership_type=membership["membershiptype"],
            payment_method=membership["paymentMethod"],
            responses=membership["responses"],
            full_name=membership["fullname"],
            updated=membership["updated"],
            membership_user_id=membership["membershipUserId"],
            manual_approval_required=membership["manualApprovalRequired"],
            email=membership["email"]
        )
        for membership in data["allMemberships"]
    ]

@dataclass
class RubricEvent:
    sort_index: int | None
    event_id: int
    event_time: datetime
    event_name: str
    private: bool
    is_recurring: bool
    total_paid: int | None
    total_received: str | None
    purchase_url : str | None

# fetches events and recurring events
# doesn't fetch events that were created by recurring events
async def fetch_events(session_id: str, society_id: str) -> list[RubricEvent]:
    data = await __api_fetch(session_id, society_id, EVENTS_SUMMARY_ENDPOINT)
    data = cast(dict[str, list[dict[str, Any]]], data["eventdetails"])
    
    events = []
    for tag, data_events in data.items():
        if not tag.isnumeric():
            continue
        
        for event in data_events:
            events.append(
                RubricEvent(
                    sort_index=event["sortindex"],
                    event_id=event["eventid"],
                    # TODO: unhardcode the timezone
                    event_time=parser.parse(event["eventTime"]).replace(tzinfo=ZoneInfo("Australia/Sydney")),
                    event_name=event["eventname"],
                    private=event["private"],
                    is_recurring=False,
                    total_paid=event["totalpaid"],
                    total_received=event["totalrev"],
                    purchase_url=event["purchaseurl"]
                )
            )
    
    for event in cast(list[dict[str, Any]], data.get("recurringEvents", [])):
        events.append(
            RubricEvent(
                sort_index=None,
                event_id=event["eventid"],
                event_time=parser.parse(event["eventTime"]).replace(tzinfo=ZoneInfo("Australia/Sydney")),
                event_name=event["eventname"],
                private=False,
                is_recurring=True,
                total_paid=None,
                total_received=None,
                purchase_url=None
            )
        )
    
    return events

@dataclass
class RubricRecurringEvent:
    event_id: int
    event_name : str
    event_address : str
    total_paid: int
    total_scanned: int
    total_received: int
    event_end_time : datetime
    event_start_time : datetime

RECURRING_CACHE_SECONDS = 10 * 60

async def fetch_recurring_event_details(session_id: str, society_id: str, series_id : int) -> list[RubricRecurringEvent]:
    # /event list_events asks for every series at once, a new date shows up within the cache time
    async def fetch() -> list[dict[str, Any]]:
        return (await __api_fetch(session_id, society_id, RECURRING_EVENTS_ENDPOINT, {"series_id": series_id}))["events"]
    events = await database.cache.json(f"rubric:{society_id}:recurring:{series_id}", RECURRING_CACHE_SECONDS, fetch)

    return [
        RubricRecurringEvent(
            event_id=event["eventid"],
            event_name=event["eventname"],
            event_address=event["eventaddress"],
            total_paid=event["totalpaid"],
            total_scanned=event["totalScanned"],
            total_received=event["totalrev"],
            event_end_time=parser.parse(event["eventendtime"]).replace(tzinfo=ZoneInfo("Australia/Sydney")),
            event_start_time=parser.parse(event["eventtime"]).replace(tzinfo=ZoneInfo("Australia/Sydney"))
        )
        for event in cast(list[dict[str, Any]], events)
    ]

@dataclass
class RubricSpecificEvent:
    event_id: int
    event_name: str
    event_description: str
    logo_url: str
    event_start_time: datetime
    event_end_time: datetime | None
    event_address: str
    society_id: int
    

async def fetch_specific_event(session_id: str, society_id: str, event_id: int) -> RubricSpecificEvent:
    data = await __api_fetch(session_id, society_id, EVENT_ENDPOINT, {"eventId": str(event_id) })    
        
    data = cast(dict[str, Any], data["eventDetails"])
        
    clean_description = re.sub(r"<[^>]+>", "", data["eventDescription"])
        
    return RubricSpecificEvent(
        event_id=data["eventId"],
        event_name=data["eventName"],
        event_description=clean_description,
        logo_url=data["logoUrl"],
        event_start_time=parser.parse(data["eventTime"]).replace(tzinfo=ZoneInfo("Australia/Sydney")),
        event_end_time=parser.parse(data["eventEndTime"]).replace(tzinfo=ZoneInfo("Australia/Sydney"))
            if "eventEndTime" in data else None,
        event_address=data["eventAddress"],
        society_id=data["societyId"]
    )

@dataclass
class RubricTicket:
    ticket_id: int
    ticket_type_name: str
    total_bill: str
    paid: bool

async def fetch_event_tickets(session_id: str, society_id: str, event_id: int) -> list[RubricTicket]:
    data = await __api_fetch(session_id, society_id, TICKET_LIST_ENDPOINT, {"eventid": str(event_id)})

    return [
        RubricTicket(
            ticket_id=ticket["ticketid"],
            ticket_type_name=ticket["tickettypename"],
            total_bill=ticket["totalbill"],
            paid=ticket["paid"]
        )
        for ticket in cast(list[dict[str, Any]], data["allTickets"])
    ]

def paid_tickets_total(tickets: list[RubricTicket]) -> tuple[Decimal, int]:
    total = Decimal("0")
    count = 0
    for ticket in tickets:
        if not ticket.paid:
            continue
        try:
            total += Decimal(ticket.total_bill.replace("$", "").replace(",", "").strip() or "0")
        except InvalidOperation:
            raise RubricAPIError(f"Unexpected ticket price: {ticket.total_bill!r}")
        count += 1
    return total, count


SETTLEMENT_LIST_ENDPOINT = "getSocietyPortalSettlementList"
SETTLEMENT_DETAIL_ENDPOINT = "getSocietyPortalSettlementDetail"
MERCH_LISTINGS_ENDPOINT = "getMerchListings"
MERCH_ORDERS_ENDPOINT = "getMerchOrders"
ARCHIVE_EVENT_ENDPOINT = "archiveEvent"
# AppServer call per docs/rubric_api.md, sent through api.hellorubric.com like getMembershipsOverview
SUBMIT_EVENT_ENDPOINT = "https://appserver.getqpay.com:9090/AppServerSwapnil/submitEvent"

async def fetch_settlements(session_id: str, society_id: str) -> dict[str, Any]:
    """Raw settlement list: `fundingsummary` (grants), `dynamicCards` and `allSettlements`."""
    return await __api_fetch(session_id, society_id, SETTLEMENT_LIST_ENDPOINT)

async def fetch_settlement_detail(session_id: str, society_id: str, settlement_id: int) -> dict[str, Any]:
    # NOTE: rubric's own settlement_detail page sends sid as a number, a string gives "Invalid sessionid"
    return await __api_fetch(session_id, society_id, SETTLEMENT_DETAIL_ENDPOINT, {"sid": settlement_id})

def _first_list(data: dict[str, Any], *keys: str) -> list[dict[str, Any]]:
    # portal falls back between these keys, response shape isnt documented
    return next((data[k] for k in keys if isinstance(data.get(k), list)), [])

async def fetch_merch_listings(session_id: str, society_id: str) -> list[dict[str, Any]]:
    return _first_list(await __api_fetch(session_id, society_id, MERCH_LISTINGS_ENDPOINT), "items", "merch", "listings")

async def fetch_merch_orders(session_id: str, society_id: str) -> list[dict[str, Any]]:
    return _first_list(await __api_fetch(session_id, society_id, MERCH_ORDERS_ENDPOINT), "orders", "data")

async def archive_event(session_id: str, society_id: str, event_id: int) -> None:
    await __api_fetch(session_id, society_id, ARCHIVE_EVENT_ENDPOINT, {"eventid": event_id})

FormAnswer = str | list[dict[str, Any]]
CHOICE_QUESTION_TYPES = ("multichoice", "grant_type")

def form_responses(questions: list[dict[str, Any]], answers: Mapping[str, FormAnswer]) -> list[dict[str, Any]]:
    # a choice answer is the start of its option label, a list is used as the responses as is (event pickers, tables)
    out = []
    for question in questions:
        q = dict(question)
        answer = answers.get(str(q.get("questionId")))
        if isinstance(answer, list):
            q["responses"] = answer
        elif answer is not None:
            if q.get("questionType") in CHOICE_QUESTION_TYPES:
                option = next((o for o in q["options"] if str(o.get("description", "")).strip().startswith(answer)), None)
                if option is None:
                    raise RubricAPIError(f"Arc form question {q['questionId']} has no option starting with {answer!r}")
                q["responses"] = [{"optionId": str(option["optionId"]), "value": option["description"]}]
            else:
                q["responses"] = [{"optionId": q["options"][0]["optionId"], "value": answer}]
        out.append(q)
    return out

UPLOAD_URL = "https://uploadfile.hellorubric.com"

async def upload_file(data: bytes, filename: str) -> str:
    # rubric's own form page uploads without a session
    form = aiohttp.FormData()
    form.add_field("file", data, filename=filename)
    try:
        async with aiohttp.ClientSession(timeout=UPLOAD_TIMEOUT) as session:
            async with session.post(UPLOAD_URL, data=form) as resp:
                text = await resp.text()
    except NETWORK_ERRORS as e:
        raise RubricUnreachable(f"Couldn't upload {filename} to Rubric, try again later.") from e
    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        raise RubricAPIError(f"Rubric wouldn't take {filename}: {text[:100]}")
    if not result.get("success") or not result.get("fileurl"):
        raise RubricAPIError(f"Rubric wouldn't take {filename}: {result.get('usererror', 'no reason given')}")
    return str(result["fileurl"])

async def fetch_form_submissions(session_id: str, society_id: str) -> list[dict[str, Any]]:
    # status is one of submitted, approved, rejected, draft
    return (await __api_fetch(session_id, society_id, "getSocietyForms")).get("submissions", [])

async def rescind_submission(session_id: str, society_id: str, uuid: str) -> None:
    await __api_fetch(session_id, society_id, "archiveSubmission", {"uuid": uuid})

MAYBE_SAVED = "Lost Rubric mid-submit, check Rubric's forms before retrying so it isnt filed twice."

async def submit_form(session_id: str, society_id: str, form_id: int, answers: Mapping[str, FormAnswer],
                      draft: bool = False) -> str:
    # mirrors the portal's submit_form page (form_helper.js fh_submitForm)
    # getForm fails w/ "Sorry something went wrong" without the page url
    page = {"currentUrl": f"https://portal.hellorubric.com/submit_form?fid={form_id}"}
    form = await __api_fetch(session_id, society_id, "getForm", {"formId": form_id, **page})
    generated = str(uuid4())
    # WARNING: never send onlycheck, any value (even false) makes rubric only validate, say success and save nothing
    try:
        data = await __api_fetch(session_id, society_id, "submitFormResponse", {
            **page, "form_id": form_id, "generateduuid": generated, "draft": draft, "societyid": society_id,
            "questions": form_responses(form.get("questions", []), answers)})
    except RubricUnreachable as e:
        raise RubricMaybeSaved(MAYBE_SAVED) from e
    uuid = str(data.get("uuid") or generated)
    # success alone doesnt mean it saved, so check the submission exists
    try:
        await __api_fetch(session_id, society_id, "getFormSubmission", {
            "uuid": uuid, "currentUrl": f"https://portal.hellorubric.com/submit_form?uuid={uuid}"})
    except RubricUnreachable as e:  # outage says nothing about whether it saved
        raise RubricMaybeSaved(MAYBE_SAVED) from e
    except RubricAPIError:
        raise RubricAPIError("Rubric said the form was submitted but didn't save it")
    return uuid

async def submit_event(session_id: str, society_id: str, name: str, description: str, address: str, start: datetime,
                       end: datetime, private: bool, draft: bool, event_type: str, form_id: int,
                       answers: dict[str, FormAnswer]) -> tuple[int, str]:
    """Files the union's event form, then creates the event against it. Returns (event id, portal url)."""
    form_uuid = await submit_form(session_id, society_id, form_id, answers, draft)
    body = "<br>".join(html.escape(description).splitlines())
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    # mirrors the portal's eventwizard submitEvent, rubric gives "Sorry something went wrong" w/ fields missing
    details: dict[str, Any] = {
        "eventName": name, "eventAddress": address, "eventAddressExtra": "", "facebookURL": "",
        "recurringTicketsStartAmount": "", "totalTickets": "", "numGroups": "", "ticketsPerGroup": "",
        "maxTicketsPerOrder": "10", "feeType": "ontop", "eventURL": f"{slug}-{uuid4().hex[:6]}",
        "eventStartDate": start.strftime("%Y-%m-%d %H:%M:00"), "eventEndDate": end.strftime("%Y-%m-%d %H:%M:00"),
        "timezone": "Australia/Sydney", "isPrivate": int(private), "isTicketless": 1, "draft": draft,
        "prevent_multiple_orders": False, "description": base64.b64encode(f"<p>{body}</p>".encode()).decode(),
        "tickets": [], "bundledMerchItemIds": [], "action": "create", "uuid": str(uuid4()), "oldQuestionFormat": False,
        "eventtype": event_type, "metaFormResponseUUID": form_uuid,
    }
    try:
        event_id = int((await __api_fetch(session_id, society_id, SUBMIT_EVENT_ENDPOINT, details))["communicateeventid"])
    except RubricUnreachable as e:
        # NOTE: might have made the event already, rescinding would strip its arc form
        raise RubricMaybeSaved("Lost Rubric mid-create, check Rubric's events before retrying so it isnt made twice.") from e
    except (RubricAPIError, KeyError, ValueError):
        # dont leave the form response behind w/ no event
        with contextlib.suppress(RubricAPIError):
            await rescind_submission(session_id, society_id, form_uuid)
        raise
    return event_id, f"https://portal.hellorubric.com/event_manage?eventId={event_id}"
