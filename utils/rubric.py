import aiohttp
import json

from dataclasses import dataclass

import logging

API_BASE = "https://api.hellorubric.com/"
MEMBERSHIPS_OVERVIEW_ENDPOINT = "https://appserver.getqpay.com:9090/AppServerFive/getMembershipsOverview"
MEMBERSHIPS_LIST_ENDPOINT = "getSocietyPortalMembershipList"

async def fetch_membership_count(session_id: str, email: str) -> str:
    async with aiohttp.ClientSession() as session:
        logging.info("Fetching membership count")
        details = {
            "sessionid": session_id,
            "email": email  # email not necessary but will cause 12 second query if omitted
        }

        req_data = {
            "details": json.dumps(details),
            "endpoint": MEMBERSHIPS_OVERVIEW_ENDPOINT
        }

        async with session.post(API_BASE, data=req_data,
                                headers={"Content-Type": "application/x-www-form-urlencoded"}) as resp:
            if resp.status == 200:
                data = await resp.json()
                if not data["success"]:
                    return None
                
                logging.debug(f"fetched membership count: {data=}")
                active_members: str = data["activemembers"]
                return active_members
            else:
                # TODO: figure out whats the best exception to use here
                raise Exception(
                    f"Error fetching membership count: {resp.status}")

@dataclass
class Membership:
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

async def fetch_memberships(session_id: str, email: str) -> list[Membership]:
    async with aiohttp.ClientSession() as session:
        logging.info("Fetching membership list")
        
        details = {
            "sessionid" : session_id,
            "email" : email
        }

        req_data = {
            "details": json.dumps(details),
            "endpoint" : MEMBERSHIPS_LIST_ENDPOINT
        }

        async with session.post(API_BASE, data=req_data,
                                headers={"Content-Type": "application/x-www-form-urlencoded"}) as resp:
            if resp.status == 200:
                data = await resp.json()
                if not data["allMemberships"]:
                    return None

                return [
                    Membership(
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
            else:
                raise Exception(
                    f"Error fetching membership count: {resp.status}")

        