import logging
import random
import time
from database import User as UserData
from discord.ext import commands
from utils.categories import ECONOMY
from discord import (app_commands, Interaction, User, Member, Embed, Color, Message, ButtonStyle, HTTPException)
from discord.ui import View, Button, button
from database import database, CooldownType
from config import config

from utils.embeds import BRAND_COLOR, error_embed, success_embed, fail_embed, dm_quietly, progress_bar
from utils.economy.detect import get_keyword_count
from utils.economy.house import credit, restore_cooldown
from utils.economy.levels import ActivityTracker, level_rewards, message_xp, render_level_card
from utils.economy.economy import (DAILY_COOLDOWN, WEEKLY_COOLDOWN, WORK_COOLDOWN, FORAGE_COOLDOWN, WEEKLY_REWARD,
                           WORK_LINES, JOBS, RECIPES, PRESTIGE_LEVEL, PRESTIGE_BONUS, HEIST_COOLDOWN,
                           HEIST_LOBBY_SECONDS, HEIST_STAKE, HEIST_MIN_TARGET_BANK, daily_reward, next_streak,
                           work_pay, roll_loot, earn_multiplier, prestige_cost, missing_ingredients,
                           heist_chance, heist_split)
from utils.economy.items import get_item_by_id, PADLOCK, RARITY_EMOJI
from views.portal import ConfirmView
from utils.economy.trivia import (Question, TriviaError, fetch_question, REWARDS as TRIVIA_REWARDS,
                          CATEGORIES as TRIVIA_CATEGORIES)
from utils.games import geoguess, wikiguess
from discord.ui import Modal, TextInput
from typing import Literal

import aiohttp
import asyncio
import io
from discord import File

_economy = config.economy
TRIVIA_SECONDS = _economy.trivia_seconds
# per person starting questions, also keeps us under api rate limit
TRIVIA_COOLDOWN = _economy.trivia_cooldown_seconds
GEOGUESS_SECONDS = _economy.geoguess_seconds
GEOGUESS_COOLDOWN = _economy.geoguess_cooldown_seconds
GEOGUESS_MAX_COINS = _economy.geoguess_max_coins
WIKIGUESS_REWARD = _economy.wikiguess_reward
WIKIGUESS_SECONDS = _economy.wikiguess_seconds
WIKIGUESS_COOLDOWN = _economy.wikiguess_cooldown_seconds
MEDALS = ["1.", "2.", "3."]
COOLDOWN_SECONDS = {
    CooldownType.short: config.short_cooldown,
    CooldownType.medium: config.medium_cooldown,
    CooldownType.long: config.long_cooldown,
}




class Currency(commands.GroupCog, name="currency", description="coins and stuff", group_extras={"category": ECONOMY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.activity = ActivityTracker()

        self.currency_cooldown = {kind: commands.CooldownMapping.from_cooldown(1, seconds, commands.BucketType.user)
                                  for kind, seconds in COOLDOWN_SECONDS.items()}

    @commands.Cog.listener()
    async def on_message(self, message: Message):
        if message.author.bot:
            return

        # capped so spam cant out earn /currency work
        count = min(get_keyword_count(message.content), 5)
        multiplier = self.activity.record(message.author.id, time.monotonic())

        if count == 0 and multiplier is None:
            return

        user_data = await database.users.get_by_id(message.author.id)
        user_data.word_count += count

        logging.debug(f"Word count: {user_data.word_count}")

        if count:
            mapping = self.currency_cooldown.get(
                user_data.cooldown_type, self.currency_cooldown[CooldownType.medium])
            bucket = mapping.get_bucket(message)
            if bucket is None or bucket.update_rate_limit() is None:
                user_data.wallet += config.base_currency_reward * count

        gained = user_data.add_xp(message_xp(multiplier)) if multiplier else 0

        if await database.users.update_by_id(user_data.id, user_data) and gained and message.guild:
            await self.show_level_up(message, user_data, gained)

    async def show_level_up(self, message: Message, user_data: UserData, gained: int):
        assert message.guild is not None
        settings = await database.misc.get_by_id(message.guild.id)
        if settings is None or not settings.level_up_cards:
            return
        rewards = level_rewards(range(user_data.level - gained + 1, user_data.level + 1))
        try:
            avatar = await message.author.display_avatar.replace(size=256, format="png").read()
            card = await asyncio.to_thread(render_level_card, avatar, user_data.level, rewards,
                                           user_data.current_xp, user_data.xp_to_next_level)
            await message.reply(file=File(card, "level_up.png"), mention_author=False)
        except HTTPException:
            logging.warning(f"Couldn't post a level up card in {message.channel.id}")

    @app_commands.command(name="inject", description="(owner only) add coins to the house wallet")
    @app_commands.describe(amount="coins to give the house")
    async def inject(self, interaction: Interaction, amount: app_commands.Range[int, 1, 1_000_000_000_000]):
        await interaction.response.defer(ephemeral=True)
        if not await self.bot.is_owner(interaction.user):
            await interaction.followup.send(embed=error_embed(">:( you are not owner"))
            return
        assert self.bot.user is not None
        house = await database.users.get_by_id(self.bot.user.id)
        house.wallet += amount
        await database.users.update_by_id(house.id, house)
        logging.info(f"{interaction.user.id} injected {amount} coins into the house")
        await interaction.followup.send(embed=success_embed(f"added {amount:,} coins, house has {house.wallet:,} now"))

    @app_commands.command(name="balance", description="check your wallet and bank (or someone else's)")
    async def balance(self, interaction: Interaction, user: User | Member | None = None):
        await interaction.response.defer()

        if not user:
            user = interaction.user

        user_data = await database.users.get_by_id(user.id)

        embed = Embed(title=f"{user.display_name}'s balance", color=BRAND_COLOR)
        embed.set_thumbnail(url=user.display_avatar.url)
        embed.add_field(name="wallet", value=f"{user_data.wallet:,}")
        embed.add_field(name="bank", value=f"{user_data.bank:,}")
        embed.add_field(name="total", value=f"{user_data.wallet + user_data.bank:,}")
        embed.add_field(name=f"level {user_data.level}", value=progress_bar(user_data.current_xp, user_data.xp_to_next_level), inline=False)
        embed.add_field(name="word count", value=f"{user_data.word_count:,}")

        await interaction.followup.send(embed=embed)

    @app_commands.command(name="deposit", description="move coins from your wallet to the bank")
    async def deposit(self, interaction: Interaction, amount: app_commands.Range[int, 1]):
        await interaction.response.defer()

        user_data = await database.users.get_by_id(interaction.user.id)

        if user_data.wallet < amount:
            await interaction.followup.send(
                embed=error_embed("not enough coins in your wallet"))
            return

        if user_data.bank + amount > user_data.bank_limit:
            await interaction.followup.send(embed=error_embed("that goes over your bank limit "
                                                              f"({user_data.bank + amount} > {user_data.bank_limit})"))
            return

        user_data.wallet -= amount
        user_data.bank += amount

        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("not enough coins in your wallet"))
            return

        await interaction.followup.send(embed=success_embed(f"deposited {amount} coins"))

    @app_commands.command(name="withdraw", description="move coins from the bank to your wallet")
    async def withdraw(self, interaction: Interaction, amount: app_commands.Range[int, 1]):
        await interaction.response.defer()

        user_data = await database.users.get_by_id(interaction.user.id)

        if user_data.bank < amount:
            await interaction.followup.send(
                embed=error_embed("not enough coins in your bank"
                                  f" (you only have {user_data.bank})"))
            return

        user_data.bank -= amount
        user_data.wallet += amount

        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("not enough coins in your bank"))
            return

        await interaction.followup.send(embed=success_embed(f"withdrew {amount} coins"))

    @app_commands.command(name="transfer", description="give coins to someone")
    @app_commands.describe(user="who gets the coins", amount="how many coins")
    async def transfer(self, interaction: Interaction, user: User, amount: app_commands.Range[int, 1]):
        await interaction.response.defer()

        if user.id == interaction.user.id:
            await interaction.followup.send(embed=error_embed("can't send coins to yourself"))
            return

        if user.bot:  # no way to ever get them back
            await interaction.followup.send(embed=error_embed("can't send coins to a bot"))
            return

        sender_data = await database.users.get_by_id(interaction.user.id)
        receiver_data = await database.users.get_by_id(user.id)

        if sender_data.wallet < amount:
            await interaction.followup.send(
                embed=error_embed("not enough coins in your wallet"
                                  f" (you only have {sender_data.wallet})"))
            return

        sender_data.wallet -= amount
        receiver_data.wallet += amount

        # debit first so coins only move if sender still has them
        if not await database.users.update_by_id(sender_data.id, sender_data):
            await interaction.followup.send(embed=error_embed("not enough coins in your wallet"))
            return
        await database.users.update_by_id(receiver_data.id, receiver_data)

        await interaction.followup.send(embed=success_embed(f"sent {amount} coins to {user.name}"))

    @app_commands.command(name="rob", description="try to rob someone's wallet")
    @app_commands.describe(user="who to rob")
    async def rob(self, interaction: Interaction, user: User):
        await interaction.response.defer()

        if user.id == interaction.user.id:
            await interaction.followup.send(embed=error_embed("can't rob yourself"))
            return

        assert self.bot.user is not None
        if user.id == self.bot.user.id:
            await interaction.followup.send(embed=error_embed("nice try, can't rob the bot"))
            return

        victim_user_data = await database.users.get_by_id(user.id)
        user_data = await database.users.get_by_id(interaction.user.id)

        if victim_user_data.wallet < 1:
            await interaction.followup.send(embed=error_embed(f"{user.name} is broke, nothing to rob"))
            return

        cooldown_time = COOLDOWN_SECONDS.get(user_data.cooldown_type, config.medium_cooldown)
        if await self.claim(interaction, "rob", cooldown_time) is None:
            return

        chance = random.randint(0, 100)

        # todo: implement chance multiplier system

        if victim_user_data.inventory.get(PADLOCK.id, 0) > 0:
            victim_user_data.inventory[PADLOCK.id] -= 1
            if victim_user_data.inventory[PADLOCK.id] <= 0:
                del victim_user_data.inventory[PADLOCK.id]
            # if padlock broke on another rob just now, fall through to normal attempt
            if await database.users.update_by_id(victim_user_data.id, victim_user_data):
                await interaction.followup.send(embed=fail_embed(f"{user.name} had a padlock, you broke it but got nothing"))
                return
            victim_user_data = await database.users.get_by_id(user.id)

        if chance > 75:
            # max since wallet may have emptied since the check above, then the guarded write fails
            amount = random.randint(1, max(victim_user_data.wallet, 1))

            robbed_dry = amount == victim_user_data.wallet
            victim_wallet = victim_user_data.wallet

            # base xp, up to double for robbing them dry (amount is at most the wallet)
            xp_earnt = int(config.base_rob_xp_reward * (1 + amount / max(victim_wallet, 1)))

            victim_user_data.wallet -= amount
            if not await database.users.update_by_id(victim_user_data.id, victim_user_data):
                await interaction.followup.send(embed=fail_embed(f"{user.name} spent their coins before you got there"))
                return
            # NOTE: reread, a level up since the first read would fail the stale write
            user_data = await database.users.get_by_id(interaction.user.id)
            user_data.add_xp(xp_earnt)
            user_data.wallet += amount
            if not await database.users.update_by_id(user_data.id, user_data):
                await credit(victim_user_data.id, amount)  # give it back instead of losing it
                await interaction.followup.send(embed=error_embed("something changed mid rob, try again"))
                return

            if robbed_dry:
                await interaction.followup.send(embed=success_embed(f"you cleaned out {user.name}, all {amount} coins"
                                                                    f" (+{xp_earnt} xp)"))
            else:
                await interaction.followup.send(embed=success_embed(f"robbed {user.name} for {amount} coins"
                                                                    f" (+{xp_earnt} xp)"))
        else:
            await interaction.followup.send(
                embed=fail_embed(f"failed to rob {user.name} lol"))

    async def claim(self, interaction: Interaction, key: str, seconds: int) -> tuple[int, UserData] | None:
        user_data = await database.users.get_by_id(interaction.user.id)
        previous_ready = await database.users.claim_cooldown(user_data.id, key, seconds, int(time.time()))
        if previous_ready is None:
            ready = user_data.cooldowns.get(key, int(time.time()))
            await interaction.followup.send(embed=error_embed(f"try again <t:{ready}:R>"))
            return None
        return previous_ready, user_data

    @staticmethod
    def boosted(user_data: UserData, coins: int) -> int:
        pet = user_data.pet
        return int(coins * earn_multiplier(user_data.prestige, pet.type if pet else None,
                                           pet.fed_at if pet else 0, int(time.time())))

    @app_commands.command(name="daily", description="grab your daily coins, come back every day for a streak bonus")
    async def daily(self, interaction: Interaction):
        await interaction.response.defer()
        if (claimed := await self.claim(interaction, "daily", DAILY_COOLDOWN)) is None:
            return
        previous_ready, user_data = claimed
        user_data.daily_streak = next_streak(user_data.daily_streak, previous_ready, int(time.time()))
        coins = self.boosted(user_data, daily_reward(user_data.daily_streak))
        user_data.wallet += coins
        await database.users.update_by_id(user_data.id, user_data)
        await interaction.followup.send(embed=success_embed(
            f"+**{coins}** coins, streak: **{user_data.daily_streak}** day(s)"))

    @app_commands.command(name="weekly", description="grab your weekly coins")
    async def weekly(self, interaction: Interaction):
        await interaction.response.defer()
        if (claimed := await self.claim(interaction, "weekly", WEEKLY_COOLDOWN)) is None:
            return
        _, user_data = claimed
        coins = self.boosted(user_data, WEEKLY_REWARD)
        user_data.wallet += coins
        await database.users.update_by_id(user_data.id, user_data)
        await interaction.followup.send(embed=success_embed(f"+**{coins}** weekly coins"))

    @app_commands.command(name="work", description="work a shift for coins")
    async def work(self, interaction: Interaction):
        await interaction.response.defer()
        if await self.claim(interaction, "work", WORK_COOLDOWN) is None:
            return
        # NOTE: reread, a level up since claim's read would fail the stale write
        user_data = await database.users.get_by_id(interaction.user.id)
        coins = self.boosted(user_data, work_pay(user_data.job, user_data.level))
        user_data.wallet += coins
        user_data.add_xp(config.base_tycoon_xp_reward)
        await database.users.update_by_id(user_data.id, user_data)
        line = (f"worked as a **{user_data.job}**, +**{coins}** coins" if user_data.job
                else random.choice(WORK_LINES).format(coins=coins) + "\nget a job with `/currency job_apply` to earn more")
        await interaction.followup.send(embed=success_embed(line))

    @app_commands.command(name="job_list", description="see the jobs you can get")
    async def job_list(self, interaction: Interaction):
        user_data = await database.users.get_by_id(interaction.user.id)
        lines = [f"**{name}**: level {job.level}+, "
                 f"{job.pay[0]}-{job.pay[1]} coins per shift" + (" (current)" if user_data.job == name else "")
                 + ("" if user_data.level >= job.level else " (locked)")
                 for name, job in JOBS.items()]
        await interaction.response.send_message(embed=Embed(title="Jobs", description="\n".join(lines), color=Color.blurple()))

    @app_commands.command(name="job_apply", description="get a job")
    @app_commands.choices(job=[app_commands.Choice(name=name, value=name) for name in JOBS])
    async def job_apply(self, interaction: Interaction, job: str):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        if user_data.level < JOBS[job].level:
            await interaction.followup.send(embed=error_embed(f"you need level {JOBS[job].level} to be a {job}"))
            return
        user_data.job = job
        await database.users.update_by_id(user_data.id, user_data)
        await interaction.followup.send(embed=success_embed(f"you are a **{job}** now, `/currency work` to start your shift"))

    @app_commands.command(name="prestige", description="reset your coins and level for a permanent earnings bonus")
    async def prestige(self, interaction: Interaction):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        cost = prestige_cost(user_data.prestige)
        if user_data.level < PRESTIGE_LEVEL or user_data.wallet + user_data.bank < cost:
            await interaction.followup.send(embed=error_embed(
                f"you need level {PRESTIGE_LEVEL} and {cost} coins (wallet + bank) to prestige"))
            return
        view = ConfirmView(interaction.user.id, "Prestige")
        await interaction.followup.send(embed=Embed(
            title=f"Prestige {user_data.prestige + 1}?", color=Color.gold(),
            description=f"you lose all your coins, your level and your job, but earn "
                        f"+{int(PRESTIGE_BONUS * 100)}% more coins forever. items and pets stay"), view=view)
        await view.wait()
        if not view.confirmed:
            return
        # NOTE: reread, otherwise coins earned during the dialog get wiped
        user_data = await database.users.get_by_id(user_data.id)
        if user_data.level < PRESTIGE_LEVEL or user_data.wallet + user_data.bank < prestige_cost(user_data.prestige):
            await interaction.followup.send(embed=error_embed("your balance changed, run `/currency prestige` again"))
            return
        user_data.wallet = 0
        user_data.bank = 0
        user_data.level, user_data.current_xp, user_data.xp_to_next_level = 0, 0, 20
        user_data.job = None
        user_data.prestige += 1
        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("your balance changed, run `/currency prestige` again"))
            return
        await interaction.followup.send(embed=success_embed(
            f"prestige **{user_data.prestige}** now, earning "
            f"+{int(PRESTIGE_BONUS * 100 * user_data.prestige)}% coins"))

    @app_commands.command(name="recipes", description="see what you can craft")
    async def recipes(self, interaction: Interaction):
        lines = []
        for output, ingredients in RECIPES.items():
            item = get_item_by_id(output)
            needs = ", ".join(f"{amount}x {get_item_by_id(i).name}" for i, amount in ingredients.items())  # type: ignore[union-attr]
            lines.append(f"**{item.name}** ({item.description}): {needs}")  # type: ignore[union-attr]
        await interaction.response.send_message(embed=Embed(title="Recipes", description="\n".join(lines), color=Color.blurple()))

    @app_commands.command(name="craft", description="craft stuff from things you found")
    @app_commands.choices(item=[app_commands.Choice(name=get_item_by_id(i).name, value=i) for i in RECIPES])  # type: ignore[union-attr]
    async def craft(self, interaction: Interaction, item: str, amount: app_commands.Range[int, 1, 100] = 1):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        if missing := missing_ingredients(user_data.inventory, item, amount):
            await interaction.followup.send(embed=error_embed("you still need " + ", ".join(
                f"{n}x {get_item_by_id(i).name}" for i, n in missing.items())))  # type: ignore[union-attr]
            return
        for ingredient, need in RECIPES[item].items():
            user_data.inventory[ingredient] -= need * amount
            if user_data.inventory[ingredient] <= 0:
                del user_data.inventory[ingredient]
        user_data.inventory[item] = user_data.inventory.get(item, 0) + amount
        # guarded write fails if ingredients got used elsewhere meanwhile
        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("you don't have the ingredients anymore"))
            return
        await interaction.followup.send(embed=success_embed(f"crafted **{amount}x {get_item_by_id(item).name}**"))  # type: ignore[union-attr]

    @app_commands.command(name="heist", description="rob someone's bank with a crew")
    @app_commands.describe(user="whose bank to rob")
    async def heist(self, interaction: Interaction, user: User):
        await interaction.response.defer()
        assert self.bot.user is not None
        if user.id in (interaction.user.id, self.bot.user.id) or user.bot:
            await interaction.followup.send(embed=error_embed("pick someone else to heist"))
            return
        target = await database.users.get_by_id(user.id)
        if target.bank < HEIST_MIN_TARGET_BANK:
            await interaction.followup.send(embed=error_embed(f"{user.name}'s bank isn't worth it (needs {HEIST_MIN_TARGET_BANK}+ coins)"))
            return
        if await self.claim(interaction, "heist", HEIST_COOLDOWN) is None:
            return

        view = HeistView(interaction.user.id, user.id)
        message = await interaction.followup.send(embed=Embed(
            title=f"Heist on {user.name}'s bank", color=Color.dark_red(),
            description=f"{interaction.user.mention} is planning a heist, join in the next {HEIST_LOBBY_SECONDS}s\n"
                        f"\n- everyone needs {HEIST_STAKE} coins in their wallet and loses it if it fails"
                        f"\n- more crew = better odds"), view=view, wait=True)
        await view.wait()
        await message.edit(view=None)

        # only crew who can still cover the stake take part
        crew = []
        for member_id in view.crew:
            member = await database.users.get_by_id(member_id)
            if member.wallet >= HEIST_STAKE:
                crew.append(member)
        if not crew:
            await interaction.followup.send(embed=fail_embed("nobody had the coins, heist called off"))
            return

        mentions = ", ".join(f"<@{m.id}>" for m in crew)
        if random.random() > heist_chance(len(crew)):
            fined = 0
            for member in crew:
                member.wallet -= HEIST_STAKE
                fined += HEIST_STAKE if await database.users.update_by_id(member.id, member) else 0
            target = await database.users.get_by_id(user.id)
            target.wallet += fined
            await database.users.update_by_id(target.id, target)
            await interaction.followup.send(embed=fail_embed(
                f"heist failed, {mentions} got caught and paid {user.name} {fined} coins"))
            return

        target = await database.users.get_by_id(user.id)
        stolen, share = heist_split(target.bank, len(crew))
        target.bank -= stolen
        if stolen == 0 or not await database.users.update_by_id(target.id, target):
            await interaction.followup.send(embed=fail_embed(f"{user.name}'s vault was empty by the time you got in"))
            return
        for member in crew:
            member.wallet += share
            await database.users.update_by_id(member.id, member)
        await dm_quietly(user, fail_embed(f"your bank got robbed by a crew of {len(crew)} for {stolen} coins"))
        await interaction.followup.send(embed=success_embed(
            f"heist worked, {mentions} stole **{stolen}** coins, **{share}** each"))

    @app_commands.command(name="trivia", description="trivia question, first right answer wins coins")
    @app_commands.describe(category="topic (default: anything)", difficulty="harder pays more")
    @app_commands.choices(category=[app_commands.Choice(name=name, value=cid) for name, cid in TRIVIA_CATEGORIES.items()])
    async def trivia(self, interaction: Interaction, category: int | None = None,
                     difficulty: Literal["easy", "medium", "hard"] | None = None):
        await interaction.response.defer()
        if (claimed := await self.claim(interaction, "trivia", TRIVIA_COOLDOWN)) is None:
            return
        try:
            question = await fetch_question(category, difficulty)
        except TriviaError as e:
            await restore_cooldown(interaction.user.id, "trivia", claimed[0])
            await interaction.followup.send(embed=error_embed(str(e)))
            return

        await self.run_quiz(interaction, question, TRIVIA_REWARDS[question.difficulty], TRIVIA_SECONDS,
                            f"Trivia: {question.category}", f"**{question.text}**", question.difficulty.title())

    @app_commands.command(name="wikiguesser", description="guess which wikipedia article a quote is from, first right answer wins coins")
    async def wikiguesser(self, interaction: Interaction):
        await interaction.response.defer()
        if (claimed := await self.claim(interaction, "wikiguesser", WIKIGUESS_COOLDOWN)) is None:
            return
        try:
            question, link = await wikiguess.fetch_question()
        except wikiguess.WikiguessError as e:
            await restore_cooldown(interaction.user.id, "wikiguesser", claimed[0])
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        await self.run_quiz(interaction, question, WIKIGUESS_REWARD, WIKIGUESS_SECONDS, "Which article is this from?",
                            "> " + question.text.replace("\n", "\n> "), "random wikipedia article", link)

    async def run_quiz(self, interaction: Interaction, question: Question, reward: int, seconds: int,
                       title: str, prompt: str, note: str, link: str | None = None):
        view = TriviaView(question, seconds)
        description = (f"{prompt}\n\n" + "\n".join(f"**{'ABCD'[i]}.** {a}" for i, a in enumerate(question.answers))
                       + f"\n\n{note} · first right answer wins **{reward}** coins")
        embed = Embed(title=title, color=Color.blurple(),
                      description=description + f" · ends <t:{int(time.time()) + seconds}:R>")
        message = await interaction.followup.send(embed=embed, view=view, wait=True)
        await view.wait()
        # relative timestamp would keep counting after game over
        embed.description = description

        correct = question.answers[question.correct]
        answer = f"**{'ABCD'[question.correct]}. {f'[{correct}]({link})' if link else correct}**"
        if view.winner is None:
            embed.add_field(name="time's up", value=f"nobody got it, it was {answer}")
            embed.color = Color.red()
        else:
            winner_data = await database.users.get_by_id(view.winner.id)
            coins = self.boosted(winner_data, reward)
            await credit(winner_data.id, coins)
            embed.add_field(name="correct", value=f"{view.winner.mention} got it with {answer}, +**{coins}** coins")
            embed.color = Color.green()
        await message.edit(embed=embed, view=None)

    @app_commands.command(name="geoguess", description="guess where a photo was taken, closer guesses win more coins")
    async def geoguess(self, interaction: Interaction):
        await interaction.response.defer()
        if (claimed := await self.claim(interaction, "geoguess", GEOGUESS_COOLDOWN)) is None:
            return
        try:
            photo = await geoguess.fetch_photo()
        except geoguess.GeoguessError as e:
            await restore_cooldown(interaction.user.id, "geoguess", claimed[0])
            await interaction.followup.send(embed=error_embed(str(e)))
            return

        view = GeoguessView()
        embed = Embed(title="Where was this taken?", color=Color.blurple(),
                      description=f"hit **Guess** and type a place or `lat, lon`, one guess each,"
                                  f" closer wins up to **{GEOGUESS_MAX_COINS}** coins"
                                  f" · ends <t:{int(time.time()) + GEOGUESS_SECONDS}:R>")
        embed.set_image(url="attachment://photo.jpg")
        message = await interaction.followup.send(embed=embed, view=view, wait=True,
                                                  file=File(io.BytesIO(photo.data), filename="photo.jpg"))
        await view.wait()

        lines = []
        ranked = sorted(view.guesses.items(), key=lambda g: geoguess.distance_km(photo.lat, photo.lon, g[1][1], g[1][2]))
        for rank, (user_id, (name, lat, lon)) in enumerate(ranked):
            km = geoguess.distance_km(photo.lat, photo.lon, lat, lon)
            points = geoguess.points_for(km)
            user_data = await database.users.get_by_id(user_id)
            coins = self.boosted(user_data, round(GEOGUESS_MAX_COINS * points / geoguess.MAX_POINTS))
            await credit(user_id, coins)
            medal = MEDALS[rank] if rank < len(MEDALS) else f"{rank + 1}."
            lines.append(f"{medal} <@{user_id}> {name[:60]} · **{km:,.0f} km** · {points:,} pts · +{coins} coins")

        osm = f"https://www.openstreetmap.org/?mlat={photo.lat}&mlon={photo.lon}#map=13/{photo.lat}/{photo.lon}"
        embed.description = f"it was near **{photo.place}** ([map]({osm}))"
        embed.add_field(name="guesses", value="\n".join(lines)[:1024] or "nobody guessed", inline=False)
        embed.set_footer(text=f"Photo: {photo.author} · {photo.license} · Mapillary")
        embed.url = photo.page
        embed.color = Color.green() if lines else Color.red()
        await message.edit(embed=embed, view=None)

    async def forage(self, interaction: Interaction, activity: str):
        await interaction.response.defer()
        if (claimed := await self.claim(interaction, activity, FORAGE_COOLDOWN)) is None:
            return
        _, user_data = claimed
        loot, coins = roll_loot(activity, lucky=user_data.inventory.get("lucky_charm", 0) > 0)
        coins = self.boosted(user_data, coins)
        user_data.wallet += coins
        item = get_item_by_id(loot.item_id) if loot.item_id else None
        if item is not None:
            user_data.inventory[item.id] = user_data.inventory.get(item.id, 0) + 1
        await database.users.update_by_id(user_data.id, user_data)
        message = loot.message.format(coins=coins)
        if item is None:
            await interaction.followup.send(embed=(success_embed if coins else fail_embed)(message))
            return
        message += (f"\n{RARITY_EMOJI[item.rarity]} **{item.rarity.title()}** item, "
                    f"sell it with `/shop sell item:{item.name}` for {item.sell} coins")
        if item.rarity in ("legendary", "mythic"):
            await interaction.followup.send(content=f"{interaction.user.mention} found a **{item.rarity.upper()}** item",
                                            embed=Embed(title=f"{RARITY_EMOJI[item.rarity]} {item.name}",
                                                        description=message, color=Color.gold()))
        else:
            await interaction.followup.send(embed=success_embed(message))

    @app_commands.command(name="fish", description="go fishing for coins and rare catches")
    async def fish(self, interaction: Interaction):
        await self.forage(interaction, "fish")

    @app_commands.command(name="hunt", description="go hunting for coins and rare finds")
    async def hunt(self, interaction: Interaction):
        await self.forage(interaction, "hunt")

    @app_commands.command(name="dig", description="dig for coins and buried treasure")
    async def dig(self, interaction: Interaction):
        await self.forage(interaction, "dig")


class GuessForm(Modal, title="where was this taken?"):
    place = TextInput(label="place or coordinates", placeholder="e.g. Kyoto, Japan or 35.01, 135.77", max_length=100)

    def __init__(self, game: "GeoguessView"):
        super().__init__()
        self.game = game

    async def on_submit(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if self.game.is_finished():
            await interaction.followup.send(embed=error_embed("time's up, round's over"), ephemeral=True)
            return
        try:
            found = await geoguess.geocode(self.place.value)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            await interaction.followup.send(embed=error_embed("couldn't look that up, try again"), ephemeral=True)
            return
        if found is None:
            await interaction.followup.send(embed=error_embed(
                f"couldn't find **{self.place.value}**, try a city or `lat, lon`"), ephemeral=True)
            return
        # check again after lookup, two quick submits would both pass the button check
        if interaction.user.id in self.game.guesses or self.game.is_finished():
            await interaction.followup.send(embed=error_embed("you already guessed"), ephemeral=True)
            return
        self.game.guesses[interaction.user.id] = found
        await interaction.followup.send(embed=success_embed(f"locked in: **{found[0][:200]}**"), ephemeral=True)


class GeoguessView(View):
    def __init__(self):
        super().__init__(timeout=GEOGUESS_SECONDS)
        # user id to (place name, lat, lon)
        self.guesses: dict[int, tuple[str, float, float]] = {}

    @button(label="Guess", style=ButtonStyle.green, emoji="📍")
    async def guess(self, interaction: Interaction, _: Button):
        if interaction.user.id in self.guesses:
            await interaction.response.send_message(embed=error_embed("you already guessed"), ephemeral=True)
            return
        await interaction.response.send_modal(GuessForm(self))


class TriviaView(View):
    def __init__(self, question: Question, seconds: int = TRIVIA_SECONDS):
        super().__init__(timeout=seconds)
        self.question = question
        self.guessed: set[int] = set()
        self.winner: User | Member | None = None
        for i, answer in enumerate(question.answers):
            option = Button(label=f"{'ABCD'[i]}. {answer}"[:80], style=ButtonStyle.blurple)
            option.callback = self.answer_callback(i)
            self.add_item(option)

    def answer_callback(self, index: int):
        async def callback(interaction: Interaction):
            if self.winner is not None:
                await interaction.response.send_message(embed=error_embed("someone already got it"), ephemeral=True)
                return
            if interaction.user.id in self.guessed:
                await interaction.response.send_message(embed=error_embed("one guess only"), ephemeral=True)
                return
            self.guessed.add(interaction.user.id)
            if index != self.question.correct:
                await interaction.response.send_message(embed=fail_embed("wrong, no more guesses for you"), ephemeral=True)
                return
            self.winner = interaction.user
            await interaction.response.defer()
            self.stop()
        return callback


class HeistView(View):
    def __init__(self, leader_id: int, target_id: int):
        super().__init__(timeout=HEIST_LOBBY_SECONDS)
        self.crew: list[int] = [leader_id]
        self.target_id = target_id

    @button(label="Join heist", style=ButtonStyle.red, emoji="🔫")
    async def join(self, interaction: Interaction, _: Button):
        if interaction.user.id in self.crew:
            await interaction.response.send_message(embed=error_embed("you are already in the crew"), ephemeral=True)
            return
        if interaction.user.id == self.target_id:
            await interaction.response.send_message(embed=error_embed("can't rob your own bank"), ephemeral=True)
            return
        self.crew.append(interaction.user.id)
        await interaction.response.send_message(embed=success_embed("you are in the crew"), ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Currency(bot))
