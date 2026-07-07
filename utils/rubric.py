import aiohttp
import json

from dataclasses import dataclass
from datetime import datetime
from typing import cast, Any, Literal, Self
from dateutil import parser
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

import uuid

import re

import logging

API_BASE = "https://api.hellorubric.com/"
MEMBERSHIPS_OVERVIEW_ENDPOINT = "https://appserver.getqpay.com:9090/AppServerFive/getMembershipsOverview"
MEMBERSHIPS_LIST_ENDPOINT = "getSocietyPortalMembershipList"
EVENTS_SUMMARY_ENDPOINT = "getSocietyPortalTicketingHomePage"
RECURRING_EVENTS_ENDPOINT = "getRecurringEventsBySeriesId"
EVENT_ENDPOINT = "https://appserver.getqpay.com:9090/AppServerSwapnil/event/details"
FORM_LIST_SUBMISSIONS_ENDPOINT = "getSocietyForms"
DELETE_SUBMISSION_ENDPOINT = "archiveSubmission"
SUBMIT_FORM_RESPONSE_ENDPOINT = "submitFormResponse"

class RubricAPIError(Exception):
    pass

async def __api_fetch(session_id: str, email: str, endpoint: str, data: dict[str, Any] = {}) -> dict[str, Any]:
    async with aiohttp.ClientSession() as session:
        details = {
            "sessionid": session_id,
            "email": email,
            **data
        }

        req_data = {
            "details": json.dumps(details),
            "endpoint": endpoint
        }

        async with session.post(API_BASE, data=req_data,
                                headers={"Content-Type": "application/x-www-form-urlencoded"}) as resp:
            if resp.status == 200:
                return await resp.json()
            else:
                raise RubricAPIError(
                    f"Error fetching {endpoint}: {resp.status}")

async def fetch_membership_count(session_id: str, email: str) -> str:
    data = await __api_fetch(session_id, email, MEMBERSHIPS_OVERVIEW_ENDPOINT)
    
    if not data["success"]:
        raise Exception("Error fetching membership count, success was false")
                    
    logging.debug(f"fetched membership count: {data=}")
    active_members: str = data["activemembers"]
    return active_members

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

async def fetch_memberships(session_id: str, email: str) -> list[RubricMembership]:
    data = await __api_fetch(session_id, email, MEMBERSHIPS_LIST_ENDPOINT)
    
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

# fetches events and reoccuring events
# doesn't fetch events that were created by reoccuring events
async def fetch_events(session_id: str, email: str) -> list[RubricEvent]:
    data = await __api_fetch(session_id, email, EVENTS_SUMMARY_ENDPOINT)
        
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
                    total_received=event["totalrev"]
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
                total_received=None
            )
        )
    
    return events

@dataclass
class RubricReoccuringEvent:
    event_id: int
    event_name : str
    event_address : str
    total_paid: int
    total_scanned: int
    total_received: int
    event_end_time : datetime
    event_start_time : datetime

async def fetch_recurring_event_details(session_id: str, email: str, series_id : int) -> list[RubricReoccuringEvent]:
    data = await __api_fetch(session_id, email, RECURRING_EVENTS_ENDPOINT, {"series_id": series_id})
    
    return [
        RubricReoccuringEvent(
            event_id=event["eventid"],
            event_name=event["eventname"],
            event_address=event["eventaddress"],
            total_paid=event["totalpaid"],
            total_scanned=event["totalScanned"],
            total_received=event["totalrev"],
            event_end_time=parser.parse(event["eventendtime"]).replace(tzinfo=ZoneInfo("Australia/Sydney")),
            event_start_time=parser.parse(event["eventtime"]).replace(tzinfo=ZoneInfo("Australia/Sydney"))
        )
        for event in cast(list[dict[str, Any]], data["events"])
    ]

@dataclass
class RubricSpecificEvent:
    event_id: int
    event_name: str
    event_description: str
    logo_url: str
    event_start_time: datetime
    event_end_time: datetime
    event_address: str
    

async def fetch_specific_event(session_id: str, email: str, event_id: int) -> RubricSpecificEvent:
    data = await __api_fetch(session_id, email, EVENT_ENDPOINT, {"eventId": str(event_id) })
    
    data = cast(dict[str, Any], data["eventDetails"])
    
    clean_description = re.sub(r"<[^>]+>", "", data["eventDescription"])
    
    return RubricSpecificEvent(
        event_id=data["eventId"],
        event_name=data["eventName"],
        event_description=clean_description,
        logo_url=data["logoUrl"],
        event_start_time=parser.parse(data["eventTime"]).replace(tzinfo=ZoneInfo("Australia/Sydney")),
        event_end_time=parser.parse(data["eventEndTime"]).replace(tzinfo=ZoneInfo("Australia/Sydney")),
        event_address=data["eventAddress"]
    )

@dataclass
class FormSubmission:
    id: int
    uuid: str
    form_id: int
    # submitted is pending
    status: Literal["approved", "rejected", "submitted"]
    created: datetime
    updated: datetime
    title: str
    type: str

async def fetch_form_submissions(session_id: str, email: str) -> list[FormSubmission]:
    data = await __api_fetch(session_id, email, FORM_LIST_SUBMISSIONS_ENDPOINT)
    
    data = cast(dict[str, Any], data["submissions"])
    
    return [
        FormSubmission(
            id=submission["id"],
            uuid=submission["uuid"],
            form_id=submission["forms_id"],
            status=submission["status"],
            created=parser.parse(submission["created"]).replace(tzinfo=ZoneInfo("Australia/Sydney")),
            updated=parser.parse(submission["updated"]).replace(tzinfo=ZoneInfo("Australia/Sydney")),
            title=submission["title"],
            type=submission["type"]
        )
        for submission in data
    ]

async def delete_form_submission(session_id: str, email: str, uuid: str) -> None:
    await __api_fetch(session_id, email, DELETE_SUBMISSION_ENDPOINT, {"uuid": uuid})

class FormResponse(BaseModel):
    # optionId is str if question type is multichoice; otherwise int
    optionId: int | str
    value: str
    rowId: int | None = None  # only present for table_upload questions
 
 
class FormQuestion(BaseModel):
    questionId: str
    responses: list[FormResponse] | None
 
 
class RubricForm(BaseModel):
    questions: list[FormQuestion] = Field(default_factory=list)


class RubricFormBuilder:
    """Fluent builder for RubricForm.
 
    Usage:
        form = (
            RubricFormBuilder()
            .question("44598").response(31743, "Oliver Guan-Yo Po")
            .question("44609").response("31771", "Yes")
            .question("44656")
                .response("31832", "2222", row_id=0)
                .response("31833", "https://...jpg", row_id=0)
            .build()
        )
    """
 
    def __init__(self) -> None:
        self._questions: dict[str, FormQuestion] = {}
        self._current: FormQuestion | None = None
 
    def question(self, question_id: str) -> Self:
        question_id = str(question_id)
        if question_id not in self._questions:
            self._questions[question_id] = FormQuestion(questionId=question_id)
        self._current = self._questions[question_id]
        return self
 
    def response(
        self,
        option_id: int | str,
        value: str,
        row_id: int | None = None,
    ) -> Self:
        if self._current is None:
            raise ValueError("Call .question(question_id) before .response()")
        self._current.responses.append(
            FormResponse(optionId=option_id, value=value, rowId=row_id)
        )
        return self
 
    def build(self) -> RubricForm:
        return RubricForm(
            questions=[q for q in self._questions.values() if q.responses]
        )

async def submit_form(session_id: str, email: str, form_id: int, form: RubricForm) -> None:
    await __api_fetch(session_id, email, SUBMIT_FORM_RESPONSE_ENDPOINT, {
            "form_id": str(form_id),
            "generateduuid" : str(uuid.uuid4()),
            "draft" : False,
            **form.model_dump(exclude_none=True)
        })


"""
upload file endpoint
POST https://uploadfile.hellorubric.com/
Form Data
file: [File Attachment]

RESPONSE:
{
    "fileurl": "https://resources.hellorubric.com/uploaded_assets/891018d7-bc48-41f2-81f4-ae961fe5baa2.jpg",
    "success": true
}
"""
