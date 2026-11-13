from typing import cast
import asyncio

import aiohttp

from database import database
from database.rubric import RubricConfig
from database.society import GrantKind, GrantSubmission
from utils.society.rubric import RubricAPIError, fetch_form_submissions, rescind_submission

RUBRIC_ERRORS = (RubricAPIError, aiohttp.ClientError, asyncio.TimeoutError)
GRANT_LABELS = {"submitting": "Submitting", "submitted": "Waiting on Arc",
                "approved": "Approved", "rejected": "Rejected"}


async def _statuses(rubric: RubricConfig) -> dict[str, str]:
    submissions = await fetch_form_submissions(rubric.session_id, rubric.society_id)
    return cast(dict[str, str], {s.get("uuid"): s.get("status") for s in submissions})


async def refresh_grants(gid: int, kind: GrantKind, grants: dict[str, GrantSubmission],
                         rubric: RubricConfig | None) -> dict[str, GrantSubmission]:
    grants = dict(grants)
    if rubric is None or not any(g.status == "submitted" for g in grants.values()):
        return grants
    try:
        statuses = await _statuses(rubric)
    except RUBRIC_ERRORS:
        return grants
    for key, grant in grants.items():
        status = statuses.get(grant.uuid or "")
        if grant.status == "submitted" and status in ("approved", "rejected"):
            grants[key] = grant.model_copy(update={"status": status})
            await database.society.set_grant(gid, kind, key, grants[key])
    return grants


async def withdraw_grant(gid: int, kind: GrantKind, key: str, grant: GrantSubmission | None,
                         rubric: RubricConfig | None) -> str | None:
    # NOTE: rubric still offers rescind after approval, this check is what makes an approved grant irreversible
    if grant is None:
        return "There's no grant to withdraw."
    if grant.status == "submitting" and grant.submitted_at is not None:
        # lost rubric mid-submit, exec was told to check rubric first, so just free it up
        # shortcut: no uuid to match so we cant tell if it reached rubric, upgrade if arc starts getting duplicates
        await database.society.set_grant(gid, kind, key, None)
        return None
    if grant.status == "submitting" or grant.uuid is None:
        return "It's still being submitted, try again in a minute."
    if rubric is None:
        return "Please setup rubric first."
    try:
        submission = next((s for s in await fetch_form_submissions(rubric.session_id, rubric.society_id)
                           if s.get("uuid") == grant.uuid), {})
        status = submission.get("status")
        if status == "approved" or grant.status == "approved":
            await database.society.set_grant(gid, kind, key, grant.model_copy(update={"status": "approved"}))
            return "Arc has approved this grant, it can't be reversed."
        # rejected or already gone on rubric, nothing to rescind, just free it up
        if status == "submitted":
            # rubric answers success to a rescind it isnt allowing, and changes nothing
            if not submission.get("allowRescindSubmission"):
                return "Rubric doesn't allow withdrawing this grant, ask Arc to reject it."
            await rescind_submission(rubric.session_id, rubric.society_id, grant.uuid)
    except RUBRIC_ERRORS as e:
        return f"Couldn't check the grant on Rubric: {e}"
    await database.society.set_grant(gid, kind, key, None)
    return None
