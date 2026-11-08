from discord import (
    TextStyle,
    Interaction,
    ChannelType,
    SelectDefaultValue,
    SelectDefaultValueType
)

from discord.ui import (
    Modal,
    TextInput,
    Label,
    ChannelSelect,
)
from discord.app_commands import AppCommandChannel
from typing import cast
from urllib.parse import urlparse
from database import WelcomeMsg, database

from utils.embeds import error_embed, success_embed

def is_valid_url(url: str) -> bool:
    try:
        result = urlparse(url)
        if result.scheme not in ["http", "https"] or not result.netloc or any(c.isspace() for c in url):
            raise ValueError()
    except ValueError:
        return False
    else:
        return True

class WelcomeMsgForm(Modal, title="Set Welcome Message"):
    def __init__(self, *, welcome_msg : WelcomeMsg | None, leave: bool = False):
        super().__init__(title="Set Leave Message" if leave else "Set Welcome Message")

        self.welcome_msg = welcome_msg
        self.leave = leave
        kind = "leave" if leave else "welcome"

        self.channel_dropdown = Label(
            text=f"{kind.title()} Channel",
            component=ChannelSelect(
                placeholder=f"Select the {kind} channel",
                channel_types=[ChannelType.text],
                required=True,
                default_values=[
                    SelectDefaultValue(id=welcome_msg.channel_id,
                                       type=SelectDefaultValueType.channel)
                ] if welcome_msg else []
            ))
        
        self.msg_title = TextInput(
            label="Title",
            max_length=256,
            default=welcome_msg.title if welcome_msg else None
        )
        
        self.msg_content = Label(
            text="Content",
            description=f"Set {kind} message content. %ping mentions the user, %name is their name",
            component=TextInput(
                style=TextStyle.long,
                max_length=4000,
                default=welcome_msg.content if welcome_msg else None
            )
        )
                
        self.image_url = Label(
            text="Image URL",
            description="This will be displayed below the welcome message content."
            "\nLeave blank to not use image URL.",
            component=TextInput(default=(welcome_msg.image_url or "") if welcome_msg else None, required=False)
        )
        self.thumbnail_url = Label(
            text="Thumbnail URL",
            description="Thumbnail for the welcome message."
            "\nLeave blank to not use thumbnail URL."
            ,
            component=TextInput(default=(welcome_msg.thumbnail_url or "") if welcome_msg else None, required=False)
        )
        
        for item in (self.channel_dropdown, self.msg_title, self.msg_content, self.image_url, self.thumbnail_url):
            self.add_item(item)
    
    async def on_submit(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        
        assert interaction.guild is not None
        
        channel_dropdown_component = cast(ChannelSelect, self.channel_dropdown.component)
        
        assert len(channel_dropdown_component.values) > 0
        
        channel = cast(AppCommandChannel, channel_dropdown_component.values[0])
        
        channel_data = interaction.guild.get_channel(channel.id)
        if channel_data is None:
            await interaction.followup.send(
                embed=error_embed("Channel not accessable for bot."))
            return

        permissions = channel_data.permissions_for(interaction.guild.me)
        if not (permissions.view_channel and permissions.send_messages):
            await interaction.followup.send(
                f"Insufficient permissions, Bot needs to be able to `View`, and `Send Messages` in {channel_data.mention}.",
                ephemeral=True
            )
            return
        
        title = self.msg_title.value
        
        content_component = cast(TextInput, self.msg_content.component)
        content = content_component.value
        
        image_url_component = cast(TextInput, self.image_url.component)
        image_url = image_url_component.value
        if image_url and not is_valid_url(image_url):
            await interaction.followup.send(
                embed=error_embed("Invalid image URL."))
            return
        
        thumbnail_url_component = cast(TextInput, self.thumbnail_url.component)
        thumbnail_url = thumbnail_url_component.value 
        if thumbnail_url and not is_valid_url(thumbnail_url):
            await interaction.followup.send(
                embed=error_embed("Invalid thumbnail URL."))
            return
        
        if not permissions.embed_links and (image_url or thumbnail_url):
            await interaction.followup.send(
                f"Insufficient permissions, Bot needs to be able to `Embed Links` in {channel_data.mention}.",
                ephemeral=True
            )
            return
    
        await database.misc.set_welcome_msg(
            interaction.guild.id,
            WelcomeMsg(
                channel_id=channel.id,
                title=title,
                content=content,
                thumbnail_url=thumbnail_url or None,
                image_url=image_url or None
        ), "leave_msg" if self.leave else "welcome_msg")

        await interaction.followup.send(
            embed=success_embed(
                f"Successfully set {'leave' if self.leave else 'welcome'} message."
        ))
        
