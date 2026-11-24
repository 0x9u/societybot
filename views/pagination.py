import discord
from discord import Interaction, Embed, Message, User, Member, ButtonStyle
from discord.ui import View, Button, Select
from dataclasses import dataclass

from collections.abc import AsyncGenerator
from utils.peekable_iterator import PeekableIterator
from utils.embeds import BRAND_COLOR, MUTED_COLOR
import asyncio

@dataclass
class Page:
    name: str
    value: str
    force_new_page: bool = False

type PageGenerator = AsyncGenerator[Page, None]

# stolen and modified from my old code 1

class PaginationView(View):
    pages: list[Embed]
    generator : PeekableIterator[Embed]
    
    current_page: int
    message: Message
    user: User | Member

    @classmethod
    async def create(
        cls,
        interaction: Interaction,
        iterator: PageGenerator,
        inline: bool = False,
        items_per_page: int = 10,
        ephemeral: bool = False,
        no_results_msg: str = "No Results",
        no_results_color: discord.Color = discord.Color.red(),
        **kwargs
    ):
        """
        Creates a view for pagination.

        @pre: interaction is already deferred.
        
        @return: PaginationView
        """
        
        # we need this classmethod since __init__ cannot be async
        view = cls(iterator, interaction.user, inline, items_per_page, **kwargs)

        # first page built before sending, the defer's "thinking..." covers the wait
        if await view.generator.has_next():
            view.pages.append(await anext(view.generator))
        else:
            view.pages.append(
                Embed(title=kwargs.get("title") or no_results_msg, description=no_results_msg, color=no_results_color))
        
        view.next_button.disabled = not await view._has_next()

        view.message = await interaction.followup.send(
            embed=await view._with_page_number(view.pages[0]), view=view, ephemeral=ephemeral, wait=True)
        return view

    def __init__(
        self,
        iterator: PageGenerator,
        user: User | Member,
        inline: bool,
        items_per_page: int = 10,
        **kwargs
    ):
        super().__init__(timeout=60)

        self.pages = []
        self.generator = PeekableIterator(self.chunk_data(iterator, items_per_page, inline, **kwargs))

        self.current_page = 0
        self.user = user
        self._turning = asyncio.Lock()
        # latest press, each one's token has its own rate limit and lasts 15 mins from that press
        self._last: Interaction | None = None

    @staticmethod
    async def chunk_data(iterator: PageGenerator, items_per_page: int, inline: bool, **kwargs) -> AsyncGenerator[Embed, None]:
        buffer : list[Page] = []
        
        def flush():
            embed = Embed(**{"color": BRAND_COLOR, **kwargs})
            for page in buffer:
                embed.add_field(
                    name=page.name, value=page.value, inline=inline)
            buffer.clear()
            return embed
        
        async for page in iterator:
            if page.force_new_page and buffer:
                yield flush()
            
            buffer.append(page)
            
            if len(buffer) == items_per_page:
                yield flush()
        
        if buffer:
            yield flush()

    async def _edit(self, **fields):
        # NOTE: edits through the opening command's token share one small rate limit bucket, so a few quick
        # presses there made discord.py silently wait seconds. the press's own token doesnt share it
        if self._last is not None:
            await self._last.edit_original_response(**fields)
        else:
            await self.message.edit(**fields)

    async def _update_message(self):
        page = await self._retrieve_page()

        self.previous_button.disabled = self.current_page == 0
        self.next_button.disabled = not await self._has_next()
        self.stop_button.disabled = False

        await self._edit(embed=await self._with_page_number(page), view=self)

    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, (Button, Select)):
                item.disabled = True

        try:
            await self._edit(view=self)
        except discord.HTTPException:
            pass  # deleted or dismissed meanwhile

    def _ignore_click(self, interaction: Interaction) -> bool:
        # double click lands before the buttons disable, and a second turn would overrun the pages
        return self.user.id != interaction.user.id or self._turning.locked()

    async def _turn_page(self, interaction: Interaction, step: int):
        async with self._turning:
            self._last = interaction
            self.current_page += step
            await self._update_message()

    @discord.ui.button(label="Back", style=ButtonStyle.secondary, disabled=True)
    async def previous_button(self, interaction: Interaction, _button: Button):
        await interaction.response.defer()

        if self._ignore_click(interaction):
            return

        await self._turn_page(interaction, -1)

    @discord.ui.button(label="Next", style=ButtonStyle.primary)
    async def next_button(self, interaction: Interaction, _button: Button):
        await interaction.response.defer()

        if self._ignore_click(interaction):
            return

        await self._turn_page(interaction, 1)

    @discord.ui.button(label="Stop", style=ButtonStyle.secondary)
    async def stop_button(self, interaction: Interaction, _button: Button):
        await interaction.response.defer()

        if self._ignore_click(interaction):
            return

        for item in self.children:
            if isinstance(item, (Button, Select)):
                item.disabled = True

        self._last = interaction
        await self._edit(embed=Embed(title="Stopped", color=MUTED_COLOR), view=self)
        
        self.stop()

    async def _with_page_number(self, page: Embed) -> Embed:
        more = await self.generator.has_next()
        if more or len(self.pages) > 1:
            # pages built as you go so the total is only known once the last one exists
            page.set_footer(text=f"page {self.current_page + 1}" + ("" if more else f" of {len(self.pages)}"))
        return page

    async def _has_next(self) -> bool:
        return self.current_page != len(self.pages) - 1 or await self.generator.has_next()

    async def _retrieve_page(self) -> Embed:
        if self.current_page >= len(self.pages):
            self.pages.append(await anext(self.generator))
        
        return self.pages[self.current_page]
