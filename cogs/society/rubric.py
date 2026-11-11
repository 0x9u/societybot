from functools import partial
from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Interaction, TextChannel, Embed, Color, NotFound
from discord.abc import Messageable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

import logging

from database import database, RubricConfig, Permission
from utils.embeds import success_embed, error_embed
from modals.society import membership_form

from utils.society.rubric import (fetch_membership_count, fetch_membership_url, fetch_memberships, fetch_merch_listings, fetch_merch_orders, RubricAPIError)
from views import PaginationView, PageGenerator, Page
from discord import File

import asyncio
import io
import re
from typing import Literal

import pandas as pd

from utils.permissions import has_permission
from utils.spreadsheets import no_formulas
from utils.society.portal import require_rubric, TZ, _member_count_cache

CRON_DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat", "sun"]

def cron_weekdays(field: str) -> str:
    # apscheduler 3 numbers weekdays from monday, crontab from sunday, names mean the same to both
    if field == "*" or not re.fullmatch(r"[\d,/*-]+", field):
        return field
    days: list[int] = []
    for part in field.split(","):
        span, _, step = part.partition("/")
        first, _, last = ("0-6" if span == "*" else span).partition("-")
        days += range(int(first), int(last or (6 if step else first)) + 1, int(step or 1))
    if not days or max(days) > 7:
        raise ValueError(f"Invalid weekday: {field}")
    return ",".join(dict.fromkeys(CRON_DAYS[d] for d in days))

def cron_trigger(cron_time: str) -> CronTrigger:
    fields = cron_time.split()
    if len(fields) == 5:
        fields[4] = cron_weekdays(fields[4])
    return CronTrigger.from_crontab(" ".join(fields), timezone=TZ)


async def membership_rubric(interaction: Interaction) -> RubricConfig | None:
    rubric = await require_rubric(interaction)
    if rubric is not None and not rubric.content:
        await interaction.followup.send(embed=error_embed("Please setup rubric membership first."))
        return None
    return rubric


class Rubric(commands.GroupCog, name="rubric", description="Rubric commands", group_extras={"category": SOCIETY}):
    membership_group = app_commands.Group(name="membership", description="The membership count message")
    merch_group = app_commands.Group(name="merch", description="Merch on Rubric")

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
                self.scheduler.add_job(self.__update_membership_message, cron_trigger(rubric.cron_time),
                                       args=[rubric], id=str(rubric.id), replace_existing=True)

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
            _member_count_cache.pop(guild_id, None)

        # re-running setup just swaps the credentials (e.g. an expired session), the membership display stays
        if config is None:
            config = RubricConfig(_id=guild_id, session_id=session_id, society_id=society_id)
        else:
            config.session_id, config.society_id = session_id, society_id
        await database.rubrics.update_by_id(guild_id, config, upsert=True)

        await interaction.followup.send(embed=success_embed("Setup completed for rubric."))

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

    @app_commands.command(name="membership_url", description="Get the link people use to buy a membership on Rubric.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def membership_url(self, interaction: Interaction):
        await interaction.response.defer()
        if (rubric := await require_rubric(interaction)) is None:
            return
        try:
            url = await fetch_membership_url(rubric.session_id, rubric.society_id)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        if url is None:
            await interaction.followup.send(embed=error_embed("This society hasn't set a membership link on Rubric yet."))
            return
        await interaction.followup.send(embed=success_embed(f"Membership link: {url}"))

    @app_commands.command(name="export_members", description="Download the Rubric membership list (contains personal info).",
                          extras={"permission": Permission.RUBRIC})
    @app_commands.describe(status="Which memberships (Default: active)")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def export_members(self, interaction: Interaction, status: Literal["active", "expired", "pending"] = "active"):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await require_rubric(interaction)) is None:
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

    @membership_group.command(name="setup", description="Setup rubric membership display",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def setup_membership(self, interaction: Interaction):
        assert interaction.guild is not None
        current = await database.rubrics.get_by_id(interaction.guild.id)
        form = membership_form((current and current.title) or None, (current and current.content) or None,
                               f"#{current.color:06x}" if current and current.color else None)
        await form.send(interaction, retry=partial(self.setup_membership.callback, self))
        await form.wait()
        if form.submit_interaction is None:
            return
        interaction = form.submit_interaction
        assert interaction.guild is not None
        title, content, color = form["title"], form["content"], form["color"]

        if (rubric := await require_rubric(interaction)) is None:
            form.keep()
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
            await form.fail("Please input a valid colour.")
            return

        await database.rubrics.update_by_id(interaction.guild.id, rubric)

        await interaction.followup.send(embed=success_embed("Setup completed for rubric membership."))

    @membership_group.command(name="schedule", 
                          description="Schedule a cron job to display rubric membership to a channel.",
                          extras={"permission": Permission.RUBRIC})
    @app_commands.describe(channel="The channel to display rubric membership to.",
                           cron_time="The cron time to display rubric membership.")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def schedule_membership(self, interaction: Interaction, channel: TextChannel, cron_time: str = "0 12 * * *"):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        if (rubric := await membership_rubric(interaction)) is None:
            return

        try:
            trigger = cron_trigger(cron_time)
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

    @membership_group.command(name="update", description="Force update the displayed rubric membership.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def update_membership(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        if (rubric := await membership_rubric(interaction)) is None:
            return

        try:
            updated = await self.__update_membership_message(rubric)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        if not updated:
            await interaction.followup.send(embed=error_embed(
                "Couldn't find the membership message, run `/rubric membership schedule` first."))
            return
        await interaction.followup.send(embed=success_embed("Rubric membership updated"))

    @membership_group.command(name="display", description="Display rubric membership to a channel.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def display_membership(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        if (rubric := await membership_rubric(interaction)) is None:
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

    @merch_group.command(name="list_merch", description="List merch listings and stock.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def list_merch(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await require_rubric(interaction)) is None:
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

    @merch_group.command(name="orders", description="Download merch orders (contains personal info).",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def merch_orders(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await require_rubric(interaction)) is None:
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

def _money(value) -> float:
    try:
        return float(re.sub(r"[^0-9.\-]", "", str(value or "")) or 0)
    except ValueError:
        return 0.0

def _to_excel(rows: list[dict]) -> io.BytesIO:
    buffer = io.BytesIO()
    no_formulas(pd.DataFrame(rows)).to_excel(buffer, index=False)
    buffer.seek(0)
    return buffer


async def setup(bot: commands.Bot):
    await bot.add_cog(Rubric(bot))
