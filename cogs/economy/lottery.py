from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, Interaction, Embed, Color, Forbidden, HTTPException, NotFound

import logging
from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from database import database
from config import config
from utils.embeds import error_embed, success_embed
from utils.economy.economy import LOTTERY_TICKET_COST, MAX_TICKETS_PER_BUY, draw_winner
from utils.economy.house import credit

DRAW_TIME = CronTrigger(hour=config.economy.lottery_draw_hour, minute=0, timezone="Australia/Sydney")


def next_draw() -> int:
    return int(DRAW_TIME.get_next_fire_time(None, datetime.now(timezone.utc)).timestamp())  # pyright: ignore[reportOptionalMemberAccess]  # cron always fires again


class Lottery(commands.GroupCog, name="lottery", description="buy tickets, one winner takes the pot every night", group_extras={"category": ECONOMY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.scheduler = AsyncIOScheduler()

    async def cog_load(self):
        self.scheduler.add_job(self.draw, DRAW_TIME, id="lottery_draw", replace_existing=True, misfire_grace_time=3600, coalesce=True)
        self.scheduler.start()

    async def cog_unload(self):
        self.scheduler.shutdown(wait=False)

    @app_commands.command(name="buy", description=f"buy lottery tickets ({LOTTERY_TICKET_COST} coins each)")
    async def buy(self, interaction: Interaction, tickets: app_commands.Range[int, 1, MAX_TICKETS_PER_BUY] = 1):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        cost = tickets * LOTTERY_TICKET_COST
        user_data.wallet -= cost
        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed(f"{tickets} tickets cost {cost} coins, you don't have that"))
            return
        await database.lottery.buy(user_data.id, tickets, cost)
        await interaction.followup.send(embed=success_embed(f"bought **{tickets}** ticket(s), draw is <t:{next_draw()}:R>"))

    @app_commands.command(name="info", description="see the pot and your odds")
    async def info(self, interaction: Interaction):
        current = await database.lottery.current()
        tickets: dict[str, int] = current.get("tickets", {})
        total = sum(tickets.values())
        mine = tickets.get(str(interaction.user.id), 0)
        await interaction.response.send_message(embed=Embed(title="Lottery", color=Color.gold())
            .add_field(name="pot", value=f"**{current.get('pot', 0)}** coins")
            .add_field(name="tickets sold", value=str(total))
            .add_field(name="your tickets", value=f"{mine}" + (f" ({mine / total:.1%} chance)" if total else ""))
            .add_field(name="next draw", value=f"<t:{next_draw()}:R>"))

    async def draw(self):
        round_ = await database.lottery.take_round()
        winner_id = draw_winner(round_.get("tickets", {})) if round_ else None
        if round_ is None or winner_id is None:
            return
        pot = round_.get("pot", 0)
        await credit(winner_id, pot)
        logging.info(f"Lottery won by {winner_id} for {pot}")
        try:
            user = self.bot.get_user(winner_id) or await self.bot.fetch_user(winner_id)
            await user.send(embed=success_embed(f"you won the lottery, **{pot}** coins are in your wallet"))
        except (Forbidden, HTTPException, NotFound):
            pass  # dms closed


async def setup(bot: commands.Bot):
    await bot.add_cog(Lottery(bot))
