import discord
from discord import Interaction, Color, Embed, Message, User, ButtonStyle
from discord.ui import View, Button
from dataclasses import dataclass


@dataclass
class Page:
    name: str
    value: str
    force_new_page: bool = False


type PageData = list[Page]

# stolen and modified from my old code 1

class PaginationView(View):
    pages: list[Embed]
    current_page: int = 0
    message: Message
    user: User

    @classmethod
    async def create(
        cls,
        interaction: Interaction,
        data: PageData,
        inline: bool = False,
        items_per_page: int = 10,
        **kwargs
    ):
        """
        Creates a view for pagination.

        @pre: interaction is already deferred.
        
        @return: PaginationView
        """
        
        # we need this classmethod since __init__ cannot be async

        embed = Embed(**kwargs)
        message = await interaction.followup.send(embed=embed)

        # create object of itself
        view = cls(message, data,
                   interaction.user, inline, **kwargs)

        await message.edit(embed=view.pages[0] if view.pages else embed, view=view)
        return view

    def __init__(
        self,
        message: Message,
        data: PageData,
        user: User,
        inline: bool,
        items_per_page: int = 10,
        **kwargs
    ):
        super().__init__(timeout=60)

        self.pages = list(
            PaginationView.chunk_data(
                data, items_per_page, inline, **kwargs)
        )
        
        self.message = message
        self.user = user

        self.children[1].disabled = len(self.pages) <= 1

    @staticmethod
    def chunk_data(data: PageData, items_per_page: int, inline: bool, **kwargs):
        buffer : list[Page] = []
        
        def flush():
            embed = Embed(**kwargs)
            for page in buffer:
                embed.add_field(
                    name=page.name, value=page.value, inline=inline)
            buffer.clear()
            return embed
        
        for page in data:
            if page.force_new_page:
                yield flush()
            
            buffer.append(page)
            
            if len(buffer) == items_per_page:
                yield flush()
        
        if len(buffer) > 0:
            yield flush()

    async def update_message(self):
        await self.message.edit(embed=self.pages[self.current_page], view=self)

    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True

        await self.message.edit(view=self)

    @discord.ui.button(label="Back", style=ButtonStyle.primary, disabled=True)
    async def previous_button(self, interaction: Interaction, button: Button):
        await interaction.response.defer()

        if self.user.id != interaction.user.id:
            return

        self.current_page -= 1
        if self.current_page == 0:
            button.disabled = True
        
        self.children[1].disabled = False
        await self.update_message()

    @discord.ui.button(label="Next", style=ButtonStyle.primary)
    async def next_button(self, interaction: Interaction, button: Button):
        await interaction.response.defer()

        if self.user.id != interaction.user.id:
            return

        self.current_page += 1
        if self.current_page == len(self.pages) - 1:
            button.disabled = True
        
        self.children[0].disabled = False
        await self.update_message()

    @discord.ui.button(label="Stop", style=ButtonStyle.danger)
    async def stop_button(self, interaction: Interaction, button: Button):
        await interaction.response.defer()

        if self.user.id != interaction.user.id:
            return

        self.children[0].disabled = True
        self.children[1].disabled = True
        await self.update_message()
        
        self.stop()
