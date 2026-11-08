from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Interaction, TextChannel, Embed, Color, NotFound
from discord.abc import Messageable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

import logging

from database import database, RubricConfig, Permission
from utils.embeds import success_embed, error_embed

from utils.society.rubric import (fetch_membership_count, fetch_memberships, fetch_settlements, fetch_settlement_detail,
                          fetch_merch_listings, fetch_merch_orders, archive_event, submit_event, RubricAPIError)
from utils.society.society import event_id_autocomplete, recent_event_ids
from utils.society.portal import parse_local, audit, sync_content_post, content_autocomplete
from views import PaginationView, PageGenerator, Page
from discord import File
from discord.utils import MISSING

import asyncio
import io
import re
from typing import Literal

import pandas as pd

from utils.permissions import has_permission

class Rubric(commands.GroupCog, name="rubric", description="Rubric commands", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.scheduler = AsyncIOScheduler()

    @commands.Cog.listener()
    async def on_ready(self):
        logging.info("Rubric cog loaded")

        logging.info("Loading tasks")
        rubrics = await database.rubrics.get_all()

        for rubric in rubrics:
            logging.info(f"Loading task for {rubric.id}")
            if rubric.channel_id != 0 and rubric.message_id != 0:
                # on_ready fires again on reconnect, so replace existing jobs
                self.scheduler.add_job(self.__update_membership_message, CronTrigger.from_crontab(
                    rubric.cron_time), args=[rubric], id=str(rubric.id), replace_existing=True)

        if not self.scheduler.running:
            self.scheduler.start()

    @app_commands.command(name="setup", description="Setup rubric credentials",
                          extras={"permission": Permission.RUBRIC})
    @app_commands.describe(session_id="Your rubric session id.", society_id="Your rubric society id.")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def setup(self, interaction: Interaction, session_id: str, society_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        if not society_id.isdigit():
            await interaction.followup.send(embed=error_embed("Society id must be a number."))
            return

        guild_id = interaction.guild.id
        config = await database.rubrics.get_by_id(guild_id)
        if config is None or config.society_id != society_id:
            # saved memberships belong to the old society
            await database.membership_cache.delete_by_id(guild_id)

        # re-running setup just swaps the credentials (e.g. an expired session), the membership display stays
        if config is None:
            config = RubricConfig(_id=guild_id, session_id=session_id, society_id=society_id)
        else:
            config.session_id, config.society_id = session_id, society_id
        await database.rubrics.update_by_id(guild_id, config, upsert=True)

        await interaction.followup.send(embed=success_embed("Setup completed for rubric."))

    @app_commands.command(name="setup_membership", description="Setup rubric membership display",
                          extras={"permission": Permission.RUBRIC})
    @app_commands.describe(title="The title of the rubric.",
                           content="The content of the rubric.",
                           color="The colour of the rubric (hex).")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def setup_membership(self, interaction: Interaction, title: str, content: str, color: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
            return

        rubric.title = title
        format_index = content.find("%d")
        if format_index == -1:
            content += " %d"

        rubric.content = content

        # todo: make this a converter
        try:
            rubric.color = Color.from_str(color).value
        except ValueError:
            await interaction.followup.send(embed=error_embed("Please input a valid colour."))
            return

        await database.rubrics.update_by_id(interaction.guild.id, rubric)

        await interaction.followup.send(embed=success_embed("Setup completed for rubric membership."))

    @app_commands.command(name="schedule_membership", 
                          description="Schedule a cron job to display rubric membership to a channel.",
                          extras={"permission": Permission.RUBRIC})
    @app_commands.describe(channel="The channel to display rubric membership to.",
                           cron_time="The cron time to display rubric membership.")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def schedule_membership(self, interaction: Interaction, channel: TextChannel, cron_time: str = "0 12 * * *"):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first."))
            return

        try:
            trigger = CronTrigger.from_crontab(cron_time)
        except ValueError:
            await interaction.followup.send(embed=error_embed(f"Invalid cron time: `{cron_time}`"))
            return

        rubric.channel_id = channel.id
        rubric.cron_time = cron_time

        try:
            embed = await Rubric.__create_membership_embed(rubric)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        msg = await channel.send(embed=embed)
        rubric.message_id = msg.id
        await database.rubrics.update_by_id(rubric.id, rubric)

        if self.scheduler.get_job(str(rubric.id)):
            self.scheduler.remove_job(str(rubric.id))

        self.scheduler.add_job(self.__update_membership_message, trigger, args=[rubric], id=str(rubric.id))
        await interaction.followup.send(embed=success_embed("Rubric membership display updated."))
    
    @app_commands.command(name="update_membership", description="Force update the displayed rubric membership.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def update_membership(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first."))
            return

        try:
            updated = await self.__update_membership_message(rubric)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        if not updated:
            await interaction.followup.send(embed=error_embed(
                "Couldn't find the membership message, run `/rubric schedule_membership` first."))
            return
        await interaction.followup.send(embed=success_embed("Rubric membership updated"))

    @app_commands.command(name="display_membership", description="Display rubric membership to a channel.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def display_membership(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first."))
            return

        if not isinstance(interaction.channel, Messageable):
            await interaction.followup.send(embed=error_embed("Can't send messages in this channel."))
            return

        try:
            embed = await Rubric.__create_membership_embed(rubric)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        await interaction.channel.send(embed=embed)
        await interaction.followup.send(embed=success_embed("Rubric membership displayed."))

    async def __update_membership_message(self, rubric_info: RubricConfig) -> bool:
        # scheduled jobs hold the config from when they were made, refetch for latest content
        rubric_info = await database.rubrics.get_by_id(rubric_info.id) or rubric_info

        try:
            guild = await self.bot.fetch_guild(rubric_info.id)
            channel = await guild.fetch_channel(rubric_info.channel_id)
            if not isinstance(channel, Messageable):
                logging.error("Channel can't be messaged", stack_info=True)
                return False
            message = await channel.fetch_message(rubric_info.message_id)
        except NotFound:
            logging.error("Guild, channel or message not found", stack_info=True)
            return False


        logging.info("Updating rubric message")

        await message.edit(embed=await Rubric.__create_membership_embed(rubric_info))
        return True
        
    @staticmethod
    async def __create_membership_embed(rubric_info: RubricConfig):
        return Embed(
            title=rubric_info.title,
            description=rubric_info.content.replace("%d",
                await fetch_membership_count(rubric_info.session_id, rubric_info.society_id)
            ),
            color=rubric_info.color  # ceebs making colors an option
        )

    async def _rubric(self, interaction: Interaction) -> RubricConfig | None:
        assert interaction.guild is not None
        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if rubric is None:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
        return rubric

    @app_commands.command(name="grants", description="Arc grant funding: granted, claimed, paid and remaining.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def grants(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await self._rubric(interaction)) is None:
            return
        try:
            data = await fetch_settlements(rubric.session_id, rubric.society_id)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        embed = Embed(title="Grants", color=Color.blurple())
        for card in data.get("dynamicCards", [])[:6]:
            embed.add_field(name=str(card.get("title", "")) or "-", value=str(card.get("value", "")) or "-")
        for grant in data.get("fundingsummary", [])[:18]:
            embed.add_field(name=f"{grant.get('title', 'Grant')} ({grant.get('granttype', '')})", inline=False,
                            value=f"Granted {grant.get('totalgrant', '-')}, claimed {grant.get('totalclaimgrant', '-')}, "
                                  f"paid {grant.get('totalpaid', '-')}, remaining {grant.get('remainingBalance', '-')} "
                                  f"({grant.get('percentageused', 0)}% used)")
        if not embed.fields:
            embed.description = "No grants."
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="settlements", description="List Rubric settlements (payouts to the society).",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def settlements(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await self._rubric(interaction)) is None:
            return
        try:
            settlements = (await fetch_settlements(rubric.session_id, rubric.society_id)).get("allSettlements", [])
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        total = sum(_money(s.get("finalamount")) for s in settlements)

        async def pages() -> PageGenerator:
            for s in settlements:
                yield Page(name=f"{s.get('settlementtype', 'Settlement')} {s.get('finalamount', '')} (ID {s.get('settlementid')})",
                           value=f"{s.get('settlementdesc', '')}\n{s.get('created', '')}, ref {s.get('reference', '-')}")
        view = await PaginationView.create(interaction, pages(), title="Settlements",
                                           description=f"Total ${total:,.2f}", ephemeral=True)
        await view.wait()

    @app_commands.command(name="settlement", description="Download one settlement's breakdown.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def settlement(self, interaction: Interaction, settlement_id: app_commands.Range[int, 1]):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await self._rubric(interaction)) is None:
            return
        try:
            data = await fetch_settlement_detail(rubric.session_id, rubric.society_id, settlement_id)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        rows = data.get("allSettlements", [])
        await interaction.followup.send(
            embed=success_embed(f"**{data.get('settlementtype', 'Settlement')} {data.get('finalamount', '')}**"
                                f" for {data.get('societyname', '')}, {len(rows)} lines."),
            file=File(await asyncio.to_thread(_to_excel, rows), f"Settlement {settlement_id}.xlsx") if rows else MISSING)

    @app_commands.command(name="merch", description="List merch listings and stock.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def merch(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await self._rubric(interaction)) is None:
            return
        try:
            items = await fetch_merch_listings(rubric.session_id, rubric.society_id)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return

        async def pages() -> PageGenerator:
            for item in items:
                yield Page(name=f"{item.get('name', 'Item')} {item.get('price', '')}" + (" (hidden)" if item.get("hidden") else ""),
                           value=f"Sold {item.get('sold', '-')}, stock {item.get('stock', '-')}"
                                 + (f"\n[Buy]({item['purchaseurl']})" if item.get("purchaseurl") else ""))
        view = await PaginationView.create(interaction, pages(), title="Merch", ephemeral=True)
        await view.wait()

    @app_commands.command(name="merch_orders", description="Download merch orders (contains personal info).",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def merch_orders(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await self._rubric(interaction)) is None:
            return
        try:
            orders = await fetch_merch_orders(rubric.session_id, rubric.society_id)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        if not orders:
            await interaction.followup.send(embed=error_embed("No merch orders."))
            return
        uncollected = sum(not o.get("collected") for o in orders)
        await interaction.followup.send(embed=success_embed(f"{len(orders)} orders, {uncollected} not collected."),
                                        file=File(await asyncio.to_thread(_to_excel, orders), "Merch orders.xlsx"))

    @app_commands.command(name="export_members", description="Download the Rubric membership list (contains personal info).",
                          extras={"permission": Permission.RUBRIC})
    @app_commands.describe(status="Which memberships (Default: active)")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def export_members(self, interaction: Interaction, status: Literal["active", "expired", "pending"] = "active"):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await self._rubric(interaction)) is None:
            return
        try:
            memberships = await fetch_memberships(rubric.session_id, rubric.society_id, status)
        except (RubricAPIError, KeyError) as e:
            await interaction.followup.send(embed=error_embed(f"Couldn't fetch members: {e}"))
            return
        rows = [{"Name": m.full_name, "Email": m.email, "Type": m.membership_type.strip(), "Joined": m.created,
                 "Phone": m.phone_number, "Paid": m.price_paid, "Membership ID": m.membership_id, **m.responses}
                for m in memberships]
        await interaction.followup.send(embed=success_embed(f"{len(rows)} {status} members."),
                                        file=File(await asyncio.to_thread(_to_excel, rows), f"Members ({status}).xlsx"))

    @app_commands.command(name="archive_event", description="Archive a Rubric event.",
                          extras={"permission": Permission.EXEC})
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    @app_commands.guild_only()
    async def archive_event_(self, interaction: Interaction, event_id: str):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await self._rubric(interaction)) is None:
            return
        try:
            await archive_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError) as e:
            await interaction.followup.send(embed=error_embed(f"Couldn't archive: {e}"))
            return
        await interaction.followup.send(embed=success_embed(f"Archived event {event_id}."))

    @app_commands.command(name="publish_event", description="Create an event on Rubric.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(start="YYYY-MM-DD HH:MM", end="YYYY-MM-DD HH:MM",
                           draft="Save as a draft instead of publishing (Default: True)",
                           content_request="Content request to attach the new event to")
    @app_commands.autocomplete(content_request=content_autocomplete)
    @has_permission(Permission.EXEC)
    @app_commands.guild_only()
    async def publish_event(self, interaction: Interaction, name: app_commands.Range[str, 1, 200],
                            description: app_commands.Range[str, 1, 4000], address: app_commands.Range[str, 1, 300],
                            start: str, end: str, private: bool = False, draft: bool = True,
                            total_tickets: app_commands.Range[int, 1] | None = None,
                            content_request: str | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if (rubric := await self._rubric(interaction)) is None:
            return
        try:
            start_dt, end_dt = parse_local(start), parse_local(end)
        except ValueError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        if end_dt <= start_dt:
            await interaction.followup.send(embed=error_embed("The event must end after it starts."))
            return
        try:
            event_id, url = await submit_event(rubric.session_id, rubric.society_id, name, description, address,
                                               start_dt, end_dt, private, draft, total_tickets)
        except (RubricAPIError, KeyError, ValueError) as e:
            await interaction.followup.send(embed=error_embed(f"Rubric refused the event: {e}"))
            return

        recent_event_ids[interaction.guild.id].appendleft((name, str(event_id)))
        if content_request and (request := await database.content_requests.set_fields(
                interaction.guild.id, content_request, {"rubric_event_id": str(event_id), "status": "IN_PROGRESS"})):
            await sync_content_post(self.bot, request, f"{interaction.user.mention} published the Rubric event.")
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "rubric_event", str(event_id), name)
        await interaction.followup.send(embed=success_embed(
            f"{'Drafted' if draft else 'Published'} **{name}** (ID {event_id})." + (f"\n{url}" if url else "")
            + f"\nRun `/society prepare_event {event_id}` to start its accounting."))


def _money(value) -> float:
    try:
        return float(re.sub(r"[^0-9.\-]", "", str(value or "")) or 0)
    except ValueError:
        return 0.0

def _to_excel(rows: list[dict]) -> io.BytesIO:
    buffer = io.BytesIO()
    pd.DataFrame(rows).to_excel(buffer, index=False)
    buffer.seek(0)
    return buffer


async def setup(bot: commands.Bot):
    await bot.add_cog(Rubric(bot))
