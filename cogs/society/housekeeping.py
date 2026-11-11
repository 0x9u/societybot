"""Daily clean-up so forgotten events and claims don't hold files forever:
- claims waiting on an exec too long are rejected (their receipts deleted)
- receipts outside events are deleted once Arc's 30-day asset grant window has passed
- once a week, execs get a digest of claims still unpaid and events to commit or cull before or after their deadline"""
import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from discord.ext import commands

from cogs.society.claims import delete_receipt
from database import database
from database.society import SocietyConfig, receipt_still_useful
from utils.society.portal import TZ, audit, notify_execs, notify_user
from utils.society.rubric import RubricAPIError, fetch_specific_event

SWEEP_TIME = CronTrigger(hour=9, minute=0, timezone=TZ)
DIGEST_WEEKDAY = 0  # monday
REMIND_CLAIMS_AFTER = timedelta(days=14)
REJECT_CLAIMS_AFTER = timedelta(days=60)
DEADLINE_WARNING = timedelta(days=7)


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class Housekeeping(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.scheduler = AsyncIOScheduler()

    async def cog_load(self):
        self.scheduler.add_job(self.sweep_all, SWEEP_TIME, id="society_housekeeping", replace_existing=True,
                               misfire_grace_time=3600, coalesce=True)
        self.scheduler.start()

    async def cog_unload(self):
        self.scheduler.shutdown(wait=False)

    async def sweep_all(self):
        digest = datetime.now(TZ).weekday() == DIGEST_WEEKDAY
        for society in await database.society.get_all():
            try:  # one society's problem mustn't stop the others being cleaned
                await self.sweep(society, digest)
            except Exception:
                logging.exception(f"Housekeeping failed for {society.id}")

    async def sweep(self, society: SocietyConfig, digest: bool) -> list[str]:
        """Cleans one society, returns the digest lines (posted to execs when digest is set)."""
        lines = await self.expire_claims(society.id)
        await self.drop_old_receipts(society)
        society = await self.backfill_event_ends(society)
        lines += self.event_lines(society)
        if digest and lines:
            await notify_execs(self.bot, society.id, "Weekly clean-up", "\n".join(lines))
        return lines

    async def expire_claims(self, guild_id: int) -> list[str]:
        assert self.bot.user is not None
        lines = []
        now = datetime.now(timezone.utc)
        for claim in await database.claims.list(guild_id, ["PENDING_APPROVAL", "REIMBURSEMENT_PENDING"]):
            age = now - _utc(claim.created_at)
            # an accepted claim is owed money, so it's only ever reminded about, never rejected
            if claim.status == "PENDING_APPROVAL" and age > REJECT_CLAIMS_AFTER:
                if await database.claims.set_fields(guild_id, claim.id, {"status": "REJECTED", "decided_by": self.bot.user.id},
                                                    ["PENDING_APPROVAL"]) is None:
                    continue  # decided meanwhile
                await audit(guild_id, self.bot.user.id, "REJECT", "claim", claim.id, "No decision after 60 days")
                await delete_receipt(claim.receipt_id)
                await notify_user(self.bot, guild_id, claim.submitter_id, "Reimbursement rejected",
                                  f"Your claim for ${claim.amount:.2f} ({claim.supplier}) wasn't looked at within 60 days, "
                                  "so it was closed. Submit it again if you still need paying back.")
                lines.append(f"Closed claim `{claim.id}` (${claim.amount:.2f}, {claim.supplier}): no decision in 60 days.")
            elif age > REMIND_CLAIMS_AFTER:
                action = "accept or reject" if claim.status == "PENDING_APPROVAL" else "pay"
                lines.append(f"Claim `{claim.id}` (${claim.amount:.2f}, {claim.supplier}) has waited {age.days} days, "
                             f"{action} it.")
        return lines

    async def drop_old_receipts(self, society: SocietyConfig):
        # outside an event a receipt is only for the asset grant, nothing needs it once that window closes
        for transaction in list(society.transactions.values()):
            if (transaction.receipt_id is None or transaction.event_id is not None
                    or transaction.id in society.asset_grants or receipt_still_useful(transaction.date)):
                continue
            await database.society.drop_receipt(society.id, transaction)
            await delete_receipt(transaction.receipt_id)

    async def backfill_event_ends(self, society: SocietyConfig) -> SocietyConfig:
        # events prepared before end times were kept get theirs from Rubric, so their deadline applies too
        missing = [e for e in society.event_transactions if e not in society.event_ends and e not in society.committed_events]
        rubric = await database.rubrics.get_by_id(society.id) if missing else None
        if rubric is None:
            return society
        for event_id in missing:
            try:
                event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
            except (RubricAPIError, KeyError, ValueError):
                continue  # rubric's down or the event's gone, try again tomorrow
            end = (event.event_end_time or event.event_start_time).astimezone(timezone.utc)
            await database.society.set_event_end(society.id, event_id, end)
            society.event_ends[event_id] = end
        return society

    @staticmethod
    def event_lines(society: SocietyConfig) -> list[str]:
        lines = []
        now = datetime.now(timezone.utc)
        for event_id in society.event_transactions:
            if event_id in society.committed_events or (deadline := society.grant_deadline(event_id)) is None:
                continue
            if society.is_stale(event_id):
                lines.append(f"Event {event_id} is past its grant deadline: `/event commit {event_id}` "
                             f"(it's culled after) or `/event cull {event_id}`.")
            elif deadline - now < DEADLINE_WARNING and deadline - timedelta(days=30) < now:
                lines.append(f"Event {event_id}'s activity grant closes <t:{int(deadline.timestamp())}:R>, "
                             f"commit it with `/event commit {event_id} grant_category:...`.")
        return lines


async def setup(bot: commands.Bot):
    await bot.add_cog(Housekeeping(bot))
