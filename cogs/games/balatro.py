import re
import os
from typing import Any

from discord import app_commands, Color, Embed, Interaction, File
from utils.categories import GAMES
from discord.ext import commands

from utils.games.balatro import (
    DECK_CONFIGS, DeckType, GameState, CardRenderer
)
from utils.embeds import error_embed, success_embed, fail_embed

_CARD_TOKEN = re.compile(r"^#?(\d+)$")
_JOKER_TOKEN = re.compile(r"^[Jj](\d+)$")

_SHOP_ICON_PATH = os.path.join(os.path.dirname(__file__), "assets", "balatro", "shop_icon.gif")

# TODO: in future make this generalisable
def _send_kwargs(file: File | None) -> dict[str, Any]:
    return {"file": file} if file is not None else {}


def parse_card_indexes(s: str, max_n: int) -> list[int]:
    """
    parses #(int) into a list of indexes
    """
    if not s or not s.strip():
        raise ValueError("No indexes provided.")

    indexes: list[int] = []
    for tok in s.replace(",", " ").split():
        m = _CARD_TOKEN.match(tok)
        if not m:
            raise ValueError(f"`{tok}` isn't a valid card index. Use `#1 #2 #3` style.")
        n = int(m.group(1))
        if n < 1 or n > max_n:
            raise ValueError(f"Card `#{n}` out of range (you have #1 to #{max_n}).")
        idx = n - 1
        if idx in indexes:
            raise ValueError(f"`#{n}` was given twice.")
        indexes.append(idx)
    return indexes


def parse_joker_index(s: str, max_n: int) -> int:
    s = s.strip()
    m = _JOKER_TOKEN.match(s)
    if not m:
        raise ValueError(f"`{s}` isn't a valid joker index. Use `J1`, `J2`, etc.")
    n = int(m.group(1))
    if n < 1 or n > max_n:
        raise ValueError(f"Joker `J{n}` out of range (you have J1 to J{max_n}).")
    return n - 1


def build_state_embed(state: GameState, name: str, status: str | None = None) -> tuple[Embed, File | None]:
    if state.won:
        return Embed(
            title=":trophy: You won the run!",
            description=f"Cleared all 8 antes with the {state.deck_type.value}.",
            color=Color.gold(),
        ), None
    if state.lost:
        embed = Embed(
            title=":skull: Run over",
            description=f"Defeated by {state.current_blind.value} on Ante {state.ante}.",
            color=Color.red(),
        )
        if status:
            embed.add_field(name="-", value=status, inline=False)
        return embed, None

    if state.in_shop:
        shop_icon = File(_SHOP_ICON_PATH, filename="shop_icon.gif")
        embed = Embed(
            title=f":shopping_cart: Shop | Ante {state.ante}",
            description=(
                f"You have **${state.money}**. Reroll cost: **${state.reroll_cost}**\n"
                "Use `/balatro buy`, `/balatro sell`, `/balatro reroll`, or `/balatro next`."
            ),
            color=Color.gold(),
        )
        embed.set_thumbnail(url="attachment://shop_icon.gif")
        if state.shop_items:
            items = "\n".join(
                f"`#{i + 1}` - {item.display_name}" for i, item in enumerate(state.shop_items)
            )
        else:
            items = "*sold out - reroll or end shop*"
        embed.add_field(name="For sale", value=items, inline=False)

        if state.jokers:
            jstr = "\n".join(f"`J{i + 1}` - {j}" for i, j in enumerate(state.jokers))
        else:
            jstr = "*none*"
        embed.add_field(
            name=f"Your Jokers ({len(state.jokers)}/{state.joker_slot_limit})",
            value=jstr, inline=False,
        )

        if status:
            embed.add_field(name="-", value=status, inline=False)
        embed.set_footer(text=f"{name}'s run - {state.deck_type.value}")
        return embed, shop_icon

    embed = Embed(
        title=f":black_joker: Balatro - Ante {state.ante} - {state.current_blind.value}",
        description=(
            f"**Target:** {state.current_target():,}  |  "
            f"**Score:** {int(state.blind_score):,}\n"
            f"**Hands:** {state.hands_left}  |  **Discards:** {state.discards_left}  |  "
            f"**$**: {state.money}\n"
            "Play with `/balatro play cards:\"#1 #3 #5\"`."
        ),
        color=Color.blue(),
    )

    if state.hand:
        rows = [f"`#{i + 1}` {card}" for i, card in enumerate(state.hand)]
        embed.add_field(name=f"Hand ({len(state.hand)})", value="\n".join(rows), inline=True)
    else:
        embed.add_field(name="Hand", value="*empty*", inline=True)

    if state.jokers:
        jstr = "\n".join(f"`J{i + 1}` {j}" for i, j in enumerate(state.jokers))
    else:
        jstr = "*no jokers*"
    embed.add_field(
        name=f"Jokers ({len(state.jokers)}/{state.joker_slot_limit})",
        value=jstr, inline=True,
    )

    upgraded = {h: l for h, l in state.planet_levels.items() if l > 1}
    if upgraded:
        ptext = ", ".join(f"{h.value} Lv{l}" for h, l in upgraded.items())
        embed.add_field(name="Planet Levels", value=ptext, inline=False)

    if state.last_score and state.last_hand_played:
        c, m, t = state.last_score
        embed.add_field(
            name=f"Last hand: {state.last_hand_played.value}",
            value=f"{c:g} x {m:g} = **{int(t):,}**",
            inline=False,
        )

    if status:
        embed.add_field(name="-", value=status, inline=False)
    embed.set_footer(text=f"{name}'s run - {state.deck_type.value}")
    return embed, None


_DECK_CHOICES = [
    app_commands.Choice(name=f"{cfg.name} - {cfg.description}", value=dt.name)
    for dt, cfg in DECK_CONFIGS.items()
]


class Balatro(commands.GroupCog, name="balatro", description="Play a (mini) Balatro run", group_extras={"category": GAMES}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.renderer = CardRenderer()
        self._loaded = False
        
        self.active_games: dict[int, GameState] = {}

    def _get_state(self, user_id: int) -> GameState | None:
        return self.active_games.get(user_id)

    async def _no_run(self, interaction: Interaction):
        await interaction.followup.send(
            embed=error_embed("You don't have an active run. Start one with `/balatro start`.")
        )

    async def _wrong_phase(self, interaction: Interaction, expected: str):
        await interaction.followup.send(
            embed=error_embed(f"Wrong phase - you need to be {expected}.")
        )
    
    async def _blind_state(self, interaction: Interaction, expected: str) -> GameState | None:
        state = self._get_state(interaction.user.id)
        if not state:
            await self._no_run(interaction)
        elif state.in_shop:
            await self._wrong_phase(interaction, expected)
        elif state.won or state.lost:
            await interaction.followup.send(embed=error_embed("Run is already over."))
        else:
            return state
        return None

    async def _send_hand(self, interaction: Interaction, state: GameState):
        if state.won or state.lost or state.in_shop:
           return
        await interaction.followup.send(self.renderer.render_hand(state.hand))

    @commands.Cog.listener()
    async def on_ready(self):
        if not self._loaded:
            await self.renderer.load(self.bot)
            self._loaded = True
    
    @app_commands.command(name="start", description="Start a new Balatro run with the given deck.")
    @app_commands.describe(deck="Which deck to use for this run")
    @app_commands.choices(deck=_DECK_CHOICES)
    async def start(self, interaction: Interaction, deck: app_commands.Choice[str]):
        await interaction.response.defer()

        if interaction.user.id in self.active_games:
            await interaction.followup.send(
                embed=error_embed("You already have an active run. Use `/balatro quit` to end it.")
            )
            return

        try:
            deck_type = DeckType[deck.value]
        except KeyError:
            await interaction.followup.send(embed=error_embed("Unknown deck."))
            return

        state = GameState.new_run(interaction.user.id, deck_type)
        self.active_games[interaction.user.id] = state
        embed, file = build_state_embed(state, interaction.user.name,
                                  status=f"Started a new run on **{deck_type.value}**!")
        await interaction.followup.send(embed=embed, **_send_kwargs(file))
        await self._send_hand(interaction, state)

    @app_commands.command(name="hand", description="Show your current run state.")
    async def hand(self, interaction: Interaction):
        await interaction.response.defer()
        state = self._get_state(interaction.user.id)
        if not state:
            return await self._no_run(interaction)
        embed, file = build_state_embed(state, interaction.user.name)
        await interaction.followup.send(embed=embed, **_send_kwargs(file))
        await self._send_hand(interaction, state)

    @app_commands.command(name="play",
                          description="Play cards by index, e.g. cards:\"#1 #3 #5\"")
    @app_commands.describe(cards="Card indexes separated by spaces, e.g. \"#1 #3 #5\" (1-5 cards)")
    async def play(self, interaction: Interaction, cards: str):
        await interaction.response.defer()
        if (state := await self._blind_state(interaction, "playing a blind (use `/balatro next` to leave the shop)")) is None:
            return

        try:
            idxs = parse_card_indexes(cards, max_n=len(state.hand))
        except ValueError as e:
            return await interaction.followup.send(embed=error_embed(str(e)))

        if not (1 <= len(idxs) <= 5):
            return await interaction.followup.send(
                embed=error_embed("You must play between 1 and 5 cards.")
            )
        if state.hands_left <= 0:
            return await interaction.followup.send(embed=error_embed("No hands left this blind."))

        state.selected_indices = idxs
        chips, mult, total, log, hand_type = state.play_selected()

        breakdown = "\n".join(f"- {line}" for line in log)
        status = (f"Played **{hand_type.value}** for "
                  f"{chips:g} x {mult:g} = **{int(total):,}**\n\n"
                  f"**Scoring breakdown:**\n{breakdown}")

        if state.check_blind_clear():
            earned = state.cash_out()
            status += f"\n\n:dart: **Blind cleared!** Earned ${earned}.\nUse `/balatro shop` to see what's for sale."
            state.open_shop()
        elif state.check_blind_failed():
            state.lost = True
            self.active_games.pop(state.user_id, None)
            status += f"\n\n:skull: **Out of hands!** Final score: {int(state.blind_score):,} / {state.current_target():,}"

        if len(status) > 1000:
            status = status[:997] + "..."
        
        embed, file = build_state_embed(state, interaction.user.name, status=status)
        await interaction.followup.send(embed=embed, **_send_kwargs(file))
        await self._send_hand(interaction, state)

    @app_commands.command(name="discard",
                          description="Discard cards by index, e.g. cards:\"#2 #4\"")
    @app_commands.describe(cards="Card indexes separated by spaces, e.g. \"#2 #4\"")
    async def discard(self, interaction: Interaction, cards: str):
        await interaction.response.defer()
        if (state := await self._blind_state(interaction, "playing a blind")) is None:
            return
        if state.discards_left <= 0:
            return await interaction.followup.send(embed=error_embed("No discards left this blind."))

        try:
            idxs = parse_card_indexes(cards, max_n=len(state.hand))
        except ValueError as e:
            return await interaction.followup.send(embed=error_embed(str(e)))

        if not (1 <= len(idxs) <= 5):
            return await interaction.followup.send(
                embed=error_embed("You must discard between 1 and 5 cards.")
            )

        state.selected_indices = idxs
        n = state.discard_selected()
        embed, file = build_state_embed(
            state, interaction.user.name,
            status=f"Discarded {n} card(s) and drew new ones."
        )
        await interaction.followup.send(embed=embed, **_send_kwargs(file))
        await self._send_hand(interaction, state)

    @app_commands.command(name="sort", description="Sort your hand by rank or suit.")
    @app_commands.describe(by="Sort criterion")
    @app_commands.choices(by=[
        app_commands.Choice(name="rank", value="rank"),
        app_commands.Choice(name="suit", value="suit"),
    ])
    async def sort(self, interaction: Interaction, by: app_commands.Choice[str]):
        await interaction.response.defer()
        state = self._get_state(interaction.user.id)
        if not state:
            return await self._no_run(interaction)
        if state.in_shop or state.won or state.lost:
            return await self._wrong_phase(interaction, "playing a blind")

        if by.value == "rank":
            state.hand.sort(key=lambda c: c.rank.order, reverse=True)
        else:
            state.hand.sort(key=lambda c: (c.suit.value, -c.rank.order))
        
        embed, file = build_state_embed(
            state, interaction.user.name, status=f"Sorted by {by.value}."
        )
        await interaction.followup.send(embed=embed, **_send_kwargs(file))
        await self._send_hand(interaction, state)

    @app_commands.command(name="shop", description="Show the shop (after clearing a blind).")
    async def shop(self, interaction: Interaction):
        await interaction.response.defer()
        state = self._get_state(interaction.user.id)
        if not state:
            return await self._no_run(interaction)
        if not state.in_shop:
            return await self._wrong_phase(interaction, "in the shop (clear a blind first)")
        embed, file = build_state_embed(state, interaction.user.name)
        await interaction.followup.send(embed=embed, **_send_kwargs(file))
        await self._send_hand(interaction, state)

    @app_commands.command(name="buy",
                          description="Buy a shop item by index, e.g. item:\"#1\"")
    @app_commands.describe(item="Shop item index (e.g. #1)")
    async def buy(self, interaction: Interaction, item: str):
        await interaction.response.defer()
        state = self._get_state(interaction.user.id)
        if not state:
            return await self._no_run(interaction)
        if not state.in_shop:
            return await self._wrong_phase(interaction, "in the shop")

        try:
            idxs = parse_card_indexes(item, max_n=len(state.shop_items))
        except ValueError as e:
            return await interaction.followup.send(embed=error_embed(str(e)))
        if len(idxs) != 1:
            return await interaction.followup.send(
                embed=error_embed("Pick exactly one shop item, e.g. `#1`.")
            )

        ok, msg = state.buy_item(idxs[0])
        embed, file = build_state_embed(state, interaction.user.name, status=msg)
        if ok:
            await interaction.followup.send(embed=embed, **_send_kwargs(file))
            # no render hand obv
        else:
            await interaction.followup.send(embed=fail_embed(msg))

    @app_commands.command(name="sell",
                          description="Sell a held joker, e.g. joker:\"J2\"")
    @app_commands.describe(joker="Joker index, e.g. J1")
    async def sell(self, interaction: Interaction, joker: str):
        await interaction.response.defer()
        state = self._get_state(interaction.user.id)
        if not state:
            return await self._no_run(interaction)
        if not state.in_shop:
            return await self._wrong_phase(interaction, "in the shop")
        if not state.jokers:
            return await interaction.followup.send(embed=error_embed("You have no jokers to sell."))

        try:
            jidx = parse_joker_index(joker, max_n=len(state.jokers))
        except ValueError as e:
            return await interaction.followup.send(embed=error_embed(str(e)))

        ok, msg = state.sell_joker(jidx)
        embed, file = build_state_embed(state, interaction.user.name, msg)
        if ok:
            await interaction.followup.send(embed=embed, **_send_kwargs(file))
        else:
            await interaction.followup.send(embed=fail_embed(msg))

    @app_commands.command(name="reroll", description="Reroll the shop items.")
    async def reroll(self, interaction: Interaction):
        await interaction.response.defer()
        state = self._get_state(interaction.user.id)
        if not state:
            return await self._no_run(interaction)
        if not state.in_shop:
            return await self._wrong_phase(interaction, "in the shop")

        ok, msg = state.reroll()
        embed, file = build_state_embed(state, interaction.user.name, msg)
        if ok:
            await interaction.followup.send(embed=embed, **_send_kwargs(file))
        else:
            await interaction.followup.send(embed=fail_embed(msg))

    @app_commands.command(name="next", description="End the shop and start the next blind.")
    async def next_blind(self, interaction: Interaction):
        await interaction.response.defer()
        state = self._get_state(interaction.user.id)
        if not state:
            return await self._no_run(interaction)
        if not state.in_shop:
            return await self._wrong_phase(interaction, "in the shop")

        state.advance_blind()
        if state.won:
            self.active_games.pop(state.user_id, None)
            await interaction.followup.send(
                embed=success_embed(f"You won the run with the {state.deck_type.value}! :3")
            )
            return

        status = f"Now playing: **{state.current_blind.value}** (target {state.current_target():,})"
        embed, file = build_state_embed(state, interaction.user.name, status)
        await interaction.followup.send(embed=embed, **_send_kwargs(file))

    @app_commands.command(name="decks", description="List the available decks.")
    async def decks(self, interaction: Interaction):
        embed = Embed(title="Balatro Decks", color=Color.blue())
        for dt, cfg in DECK_CONFIGS.items():
            embed.add_field(name=cfg.name, value=cfg.description, inline=False)
        embed.set_footer(text="Use /balatro start to begin a run.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="quit", description="End your current Balatro run.")
    async def quit_run(self, interaction: Interaction):
        await interaction.response.defer()
        state = self.active_games.pop(interaction.user.id, None)
        if not state:
            return await interaction.followup.send(embed=error_embed("You don't have an active run."))
        await interaction.followup.send(embed=success_embed("Run ended."))


async def setup(bot: commands.Bot):
    await bot.add_cog(Balatro(bot))
