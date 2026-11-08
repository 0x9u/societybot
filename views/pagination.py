import discord
from discord import Interaction, Embed, Message, User, Member, ButtonStyle
from discord.ui import View, Button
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
        
        embed = PaginationView.loading_embed()
        message = await interaction.followup.send(embed=embed, ephemeral=ephemeral, wait=True)

        # create object of itself
        view = cls(message, iterator,
                   interaction.user, inline, items_per_page, **kwargs)
        
        if await view.generator.has_next():
            view.pages.append(await anext(view.generator))
        else:
            view.pages.append(
                Embed(title=kwargs.get("title") or no_results_msg, description=no_results_msg, color=no_results_color))
        
        view.next_button.disabled = not await view._has_next()

        await message.edit(embed=await view._with_page_number(view.pages[0]), view=view)
        return view

    def __init__(
        self,
        message: Message,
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
        self.message = message
        self.user = user
        self._turning = asyncio.Lock()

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

    async def _update_message(self):
        await self._show_loading()

        page = await self._retrieve_page()
        
        self.previous_button.disabled = self.current_page == 0
        self.next_button.disabled = not await self._has_next()
        self.stop_button.disabled = False
                
        await self.message.edit(embed=await self._with_page_number(page), view=self)
        
    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True

        await self.message.edit(view=self)

    def _ignore_click(self, interaction: Interaction) -> bool:
        # a double click lands before the buttons disable, and a second turn would overrun the pages
        return self.user.id != interaction.user.id or self._turning.locked()

    async def _turn_page(self, step: int):
        async with self._turning:
            self.current_page += step
            await self._update_message()

    @discord.ui.button(label="Back", emoji="◀️", style=ButtonStyle.secondary, disabled=True)
    async def previous_button(self, interaction: Interaction, _button: Button):
        await interaction.response.defer()

        if self._ignore_click(interaction):
            return

        await self._turn_page(-1)

    @discord.ui.button(label="Next", emoji="▶️", style=ButtonStyle.primary)
    async def next_button(self, interaction: Interaction, _button: Button):
        await interaction.response.defer()

        if self._ignore_click(interaction):
            return

        await self._turn_page(1)

    @discord.ui.button(label="Stop", emoji="✖️", style=ButtonStyle.secondary)
    async def stop_button(self, interaction: Interaction, button: Button):
        await interaction.response.defer()

        if self._ignore_click(interaction):
            return

        self.previous_button.disabled = True
        self.next_button.disabled = True
        button.disabled = True
        
        await self.message.edit(embed=Embed(title="⏹️ Stopped", color=MUTED_COLOR), view=self)
        
        self.stop()

    async def _with_page_number(self, page: Embed) -> Embed:
        more = await self.generator.has_next()
        if more or len(self.pages) > 1:
            # pages are built as you go, so the total is only known once the last one exists
            page.set_footer(text=f"Page {self.current_page + 1}" + ("" if more else f" of {len(self.pages)}"))
        return page

    async def _has_next(self) -> bool:
        return self.current_page != len(self.pages) - 1 or await self.generator.has_next()

    @staticmethod
    def loading_embed() -> Embed:
        return Embed(title="⏳ Loading...", color=BRAND_COLOR)
    
    async def _show_loading(self):
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True
        
        await self.message.edit(embed=self.loading_embed(), view=self)

    async def _retrieve_page(self) -> Embed:
        if self.current_page >= len(self.pages):
            self.pages.append(await anext(self.generator))
        
        return self.pages[self.current_page]
