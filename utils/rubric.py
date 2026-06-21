import aiohttp
import json

from dataclasses import dataclass
from datetime import datetime
from typing import List, Tuple, Optional, cast

import logging

API_BASE = "https://api.hellorubric.com/"
MEMBERSHIPS_OVERVIEW_ENDPOINT = "https://appserver.getqpay.com:9090/AppServerFive/getMembershipsOverview"
MEMBERSHIPS_LIST_ENDPOINT = "getSocietyPortalMembershipList"
EVENTS_SUMMARY_ENDPOINT = "getSocietyPortalTicketingHomePage"
RECURRING_EVENTS_ENDPOINT = "getRecurringEventsBySeriesId"
#NONRECURRING_EVENT_ENDPOINT = "https://appserver.getqpay.com:9090/AppServerSwapnil/event/details"

async def __api_fetch(session_id: str, email: str, endpoint: str, data: dict = {}) -> dict:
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
                raise Exception(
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

async def fetch_memberships(session_id: str, email: str) -> List[RubricMembership]:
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
    sort_index: Optional[int]
    event_id: int
    event_time: str
    event_name: str
    private: bool
    is_recurring: bool
    total_paid: Optional[int]
    total_received: Optional[str]

# fetches events and reoccuring events
# doesn't fetch events that were created by reoccuring events
async def fetch_events(session_id: str, email: str) -> List[RubricEvent]:
    current_year = str(datetime.now().year)
    data = await __api_fetch(session_id, email, EVENTS_SUMMARY_ENDPOINT)
        
    data = cast(List[dict], data["eventdetails"])
    
    events = []
    for event in cast(List[dict], data.get(current_year, [])):
        events.append(
            RubricEvent(
                sort_index=event["sortindex"],
                event_id=event["eventid"],
                event_time=event["eventTime"],
                event_name=event["eventname"],
                private=event["private"],
                is_recurring=False,
                total_paid=event["totalpaid"],
                total_received=event["totalrev"]
            )
        )
    
    for event in cast(List[dict], data.get("recurringEvents", [])):
        events.append(
            RubricEvent(
                sort_index=None,
                event_id=event["eventid"],
                event_time=event["eventTime"],
                event_name=event["eventname"],
                private=False,
                is_recurring=True,
                total_paid=None,
                total_received=None
            )
        )
    
    return events

@dataclass
class RubricReoccuringEventDetails:
    event_id: int
    event_name : str
    event_address : str
    total_paid: int
    total_scanned: int
    total_received: int
    event_end_time : str
    event_start_time : str

async def fetch_recurring_event_details(session_id: str, email: str, series_id : int) -> List[RubricReoccuringEventDetails]:
    data = await __api_fetch(session_id, email, RECURRING_EVENTS_ENDPOINT, {"series_id": series_id})
    
    return [
        RubricReoccuringEventDetails(
            event_id=event["eventid"],
            event_name=event["eventname"],
            event_address=event["eventaddress"],
            total_paid=event["totalpaid"],
            total_scanned=event["totalScanned"],
            total_received=event["totalrev"],
            event_end_time=event["eventendtime"],
            event_start_time=event["eventtime"]
        )
        for event in cast(List[dict], data["events"])
    ]
