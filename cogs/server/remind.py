from discord.ext import commands, tasks
from utils.categories import SERVER
from discord import (app_commands, Interaction, Embed, Color, AllowedMentions, Forbidden, HTTPException, NotFound,
                     Object)
from discord.abc import Messageable

import logging
from datetime import datetime, timezone

from database import database
from database.reminders import Reminder
from utils.embeds import error_embed, success_embed
from utils.server.reminders import parse_when
from config import config

MAX_REMINDERS = config.limits.max_reminders


async def reminder_autocomplete(interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
    reminders = await database.reminders.for_user(interaction.user.id)
    return [app_commands.Choice(name=f"{r.text[:70]} ({r.id})", value=r.id)
            for r in reminders if current.lower() in r.text.lower() or current in r.id][:25]


class Remind(commands.GroupCog, name="remind", description="reminders", group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.deliver.start()

    async def cog_unload(self):
        self.deliver.cancel()

    @app_commands.command(name="me", description="remind you about something later")
    @app_commands.describe(when="e.g. 10m, 2h30m, 1d, 1w, or 2026-12-01 09:00", what="what to remind you about")
    async def me(self, interaction: Interaction, when: str, what: app_commands.Range[str, 1, 500]):
        now = datetime.now(timezone.utc)
        due = parse_when(when, now)
        if due is None:
            await interaction.response.send_message(embed=error_embed(
                "can't read that time, try `10m`, `2h30m`, `1d` or `2026-12-01 09:00`, "
                "between 30 seconds and a year away"), ephemeral=True)
            return
        if len(await database.reminders.for_user(interaction.user.id)) >= MAX_REMINDERS:
            await interaction.response.send_message(embed=error_embed(
                f"you already have {MAX_REMINDERS} reminders, cancel some first"), ephemeral=True)
            return
        reminder = Reminder(user_id=interaction.user.id, channel_id=interaction.channel_id if interaction.guild else None,
                            due=due, text=what)
        await database.reminders.insert(reminder)
        await interaction.response.send_message(embed=success_embed(
            f"ok, reminding you <t:{int(due.timestamp())}:R> (<t:{int(due.timestamp())}:f>)"), ephemeral=True)

    @app_commands.command(name="list", description="see your reminders")
    async def list_(self, interaction: Interaction):
        reminders = await database.reminders.for_user(interaction.user.id)
        await interaction.response.send_message(ephemeral=True, embed=Embed(
            title="Your reminders", color=Color.blurple(),
            description="\n".join(f"`{r.id}` <t:{int(r.due.replace(tzinfo=timezone.utc).timestamp())}:R>: {r.text[:100]}"
                                  for r in reminders) or "none, set one with `/remind me`"))

    @app_commands.command(name="cancel", description="cancel one of your reminders")
    @app_commands.autocomplete(reminder=reminder_autocomplete)
    async def cancel(self, interaction: Interaction, reminder: str):
        cancelled = await database.reminders.cancel(interaction.user.id, reminder)
        await interaction.response.send_message(
            embed=success_embed("reminder cancelled") if cancelled else error_embed("you don't have that reminder"),
            ephemeral=True)

    @tasks.loop(seconds=30)
    async def deliver(self):
        # NOTE: tasks.loop only survives network errors, anything else stops reminders for good
        try:
            for reminder_id in await database.reminders.due(datetime.now(timezone.utc)):
                reminder = await database.reminders.take(reminder_id)
                if reminder is None:
                    continue
                try:
                    delivered = await self.send(reminder)
                except Exception:
                    logging.exception(f"Reminder {reminder.id} failed, retrying")
                    delivered = False
                if not delivered:
                    await database.reminders.insert(reminder)
        except Exception:
            logging.exception("Reminder delivery failed")

    @deliver.before_loop
    async def before_deliver(self):
        await self.bot.wait_until_ready()

    async def send(self, reminder: Reminder) -> bool:
        # False means temporary failure so try again
        embed = Embed(title="Reminder", description=reminder.text, color=Color.blurple())
        channel = self.bot.get_channel(reminder.channel_id or 0)
        if isinstance(channel, Messageable):
            try:
                # only ping the person its for, never roles or everyone in the text
                await channel.send(f"<@{reminder.user_id}>", embed=embed,
                                   allowed_mentions=AllowedMentions(users=[Object(reminder.user_id)], roles=False, everyone=False))
                return True
            except (Forbidden, HTTPException):
                pass  # fall back to a dm
        try:
            user = self.bot.get_user(reminder.user_id) or await self.bot.fetch_user(reminder.user_id)
            await user.send(embed=embed)
        except (Forbidden, NotFound):
            logging.warning(f"Couldn't deliver reminder {reminder.id} to {reminder.user_id}")
        except HTTPException:
            return False
        return True


async def setup(bot: commands.Bot):
    await bot.add_cog(Remind(bot))
