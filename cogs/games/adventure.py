from discord.ext import commands
from utils.categories import GAMES
from discord import (app_commands, Interaction, Embed, Color, ButtonStyle, TextStyle, User, Member, AllowedMentions,
                     HTTPException, Message)
from discord.ui import View, Button, Modal, TextInput, button

import time

from database import database
from utils.economy.house import restore_cooldown
from config import config
from utils.embeds import error_embed
from utils.games.dungeon import Run, DungeonError, MAX_TURNS, MAX_COINS_PER_RUN

START_COOLDOWN = int(config.adventure.start_cooldown_minutes * 60)
IDLE_SECONDS = int(config.adventure.idle_minutes * 60)
MAX_RELICS = config.adventure.max_relics


def render(run: Run, player: User | Member, note: str | None = None) -> Embed:
    turn = run.last
    colour = Color.green() if run.outcome == "victory" else Color.red() if run.outcome == "death" else Color.dark_teal()
    embed = Embed(title=f":map: {player.display_name}'s adventure · {run.genre}", color=colour,
                  description=turn.story if turn else "...")
    if turn and turn.items_gained:
        embed.add_field(name="Found", value=", ".join(turn.items_gained)[:1024])
    if turn and turn.coins_found:
        embed.add_field(name="Coins", value=f"+{turn.coins_found}")
    embed.add_field(name="Inventory", value=", ".join(run.inventory)[:1024] or "nothing", inline=False)
    if run.outcome == "victory":
        embed.add_field(name=":trophy: Victory!", value=f"You earned **{run.total_coins()}** coins and kept your items as relics.",
                        inline=False)
    elif run.outcome == "death":
        embed.add_field(name=":skull: The end", value="You lost everything you found on this run.", inline=False)
    elif note:
        embed.add_field(name="Ended", value=note, inline=False)
    embed.set_footer(text=f"Turn {run.turns}/{MAX_TURNS} · {run.coins}/{MAX_COINS_PER_RUN} coins found")
    return embed


class ActionForm(Modal, title="What do you do?"):
    action = TextInput(label="Your action", style=TextStyle.short, max_length=200,
                       placeholder="e.g. sneak past the guard and grab the lantern")

    def __init__(self, view: "AdventureView"):
        super().__init__()
        self.view = view

    async def on_submit(self, interaction: Interaction):
        await self.view.take_turn(interaction, self.action.value)


class AdventureView(View):
    def __init__(self, cog: "Adventure", run: Run, player: User | Member):
        super().__init__(timeout=IDLE_SECONDS)
        self.cog, self.run, self.player = cog, run, player
        self.busy = False
        self.message: Message | None = None
        self.rebuild()

    def rebuild(self):
        self.clear_items()
        if self.run.over:
            return
        for choice in (self.run.last.choices if self.run.last else []):
            option = Button(label=choice[:80], style=ButtonStyle.blurple)
            option.callback = self.choice_callback(choice)
            self.add_item(option)
        self.add_item(self.custom_action)
        self.add_item(self.give_up)

    def choice_callback(self, choice: str):
        async def callback(interaction: Interaction):
            await self.take_turn(interaction, choice)
        return callback

    async def interaction_check(self, interaction: Interaction) -> bool:
        if interaction.user.id != self.player.id:
            await interaction.response.send_message(embed=error_embed("This isn't your adventure, start your own with `/adventure start`"),
                                                    ephemeral=True)
            return False
        return True

    async def take_turn(self, interaction: Interaction, action: str):
        if self.is_finished():  # a form left open past the end of the run
            await interaction.response.send_message(embed=error_embed("This adventure is already over"), ephemeral=True)
            return
        if self.busy:
            await interaction.response.send_message(embed=error_embed("Hold on, the narrator is still writing"), ephemeral=True)
            return
        self.busy = True
        await interaction.response.defer()
        try:
            await self.run.act(action)
        except DungeonError as e:
            await interaction.followup.send(embed=error_embed(str(e)), ephemeral=True)
            return
        finally:
            self.busy = False
        await self.update(interaction)

    async def update(self, interaction: Interaction, note: str | None = None):
        self.message = interaction.message or self.message  # bot token, doesn't expire like the first followup's
        self.rebuild()
        if self.run.over or note:
            self.stop()
            await self.cog.reward(self.player, self.run, keep=self.run.outcome != "death")
        await interaction.edit_original_response(embed=render(self.run, self.player, note), view=None if self.is_finished() else self,
                                                 allowed_mentions=AllowedMentions.none())

    @button(label="Do something else", emoji="✍️", style=ButtonStyle.grey)
    async def custom_action(self, interaction: Interaction, _: Button):
        await interaction.response.send_modal(ActionForm(self))

    @button(label="Walk away", emoji="🚪", style=ButtonStyle.red)
    async def give_up(self, interaction: Interaction, _: Button):
        if self.busy:
            await interaction.response.send_message(embed=error_embed("Hold on, the narrator is still writing"), ephemeral=True)
            return
        self.busy = True  # a turn started during the defer would land after the reward is paid
        await interaction.response.defer()
        await self.update(interaction, f"You walked away with **{self.run.coins}** coins and your items.")

    async def on_timeout(self):
        # idle runs end like walking away, so nothing found is lost
        await self.cog.reward(self.player, self.run, keep=True)
        if self.message is not None:
            try:
                await self.message.edit(view=None)
            except HTTPException:
                pass  # the message is gone, the reward is what mattered


class Adventure(commands.GroupCog, name="adventure", description="AI text adventures in random worlds", group_extras={"category": GAMES}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="start", description="Start a random AI adventure, find items and coins.")
    @app_commands.describe(setting="Pick a setting yourself, e.g. 'haunted space station' (Default: random)")
    async def start(self, interaction: Interaction, setting: app_commands.Range[str, 3, 80] | None = None):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        ready = await database.users.claim_cooldown(user_data.id, "adventure", START_COOLDOWN, int(time.time()))
        if ready is None:
            await interaction.followup.send(embed=error_embed(
                f"You're still recovering from your last adventure, try again <t:{user_data.cooldowns.get('adventure', 0)}:R>"))
            return
        run = Run(setting)
        try:
            await run.act(None)
        except DungeonError as e:
            await restore_cooldown(user_data.id, "adventure", ready)
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        view = AdventureView(self, run, interaction.user)
        view.message = await interaction.followup.send(embed=render(run, interaction.user), view=view,
                                                       allowed_mentions=AllowedMentions.none(), wait=True)

    @app_commands.command(name="relics", description="See the items you've kept from adventures.")
    async def relics(self, interaction: Interaction, user: User | None = None):
        target = user or interaction.user
        user_data = await database.users.get_by_id(target.id)
        await interaction.response.send_message(embed=Embed(
            title=f":amphora: {target.display_name}'s relics", color=Color.gold(),
            description="\n".join(f"• {r}" for r in reversed(user_data.relics)) or "Nothing yet, go on an `/adventure start`"),
            allowed_mentions=AllowedMentions.none())

    async def reward(self, player: User | Member, run: Run, keep: bool):
        if run.rewarded:
            return
        run.rewarded = True
        coins = run.total_coins() if keep else 0
        if not coins and not (keep and run.inventory):
            return
        user_data = await database.users.get_by_id(player.id)
        user_data.wallet += coins
        if keep:
            user_data.relics = (user_data.relics + run.inventory)[-MAX_RELICS:]
        await database.users.update_by_id(user_data.id, user_data)


async def setup(bot: commands.Bot):
    await bot.add_cog(Adventure(bot))
