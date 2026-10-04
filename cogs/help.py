from discord.ext import commands
from discord import app_commands, Interaction

from typing import cast

from database import Permission

from views import PaginationView, PageGenerator, Page

_FIELD_VALUE_LIMIT = 400

def chunk_lines(lines: list[str], max_length: int) -> list[str]:
    """Group lines into chunks where each chunk's joined length <= max_length."""
    chunks: list[str] = []
    buffer: list[str] = []
    buffer_length = 0

    for line in lines:
        added_length = len(line) + (1 if buffer else 0)

        if buffer and buffer_length + added_length > max_length:
            chunks.append("\n".join(buffer))
            buffer = [line]
            buffer_length = len(line)
        else:
            buffer.append(line)
            buffer_length += added_length

    if buffer:
        chunks.append("\n".join(buffer))

    return chunks

def gen_command_str(command: app_commands.Command) -> str:
    command_str = f"`/{command.name}` - {command.description or 'No description'}"
    if "permission" in command.extras:
        perm = cast(Permission, command.extras["permission"])
        command_str += f"\n    Permission: `{perm.name}`"
    return command_str

class Help(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="help", description="Display help information for all commands")
    async def help(self, interaction: Interaction):
        await interaction.response.defer()

        async def page_generator() -> PageGenerator:
            for command in self.bot.tree.get_commands():
                command_details : list[str] = []
                
                if isinstance(command, app_commands.Group):
                    subcommands = command.commands
                    if len(subcommands) == 0:
                        continue
                    
                    command_details.append(f"`/{command.name}` - {command.description or 'No description'}")
                    for subcommand in subcommands:
                        assert isinstance(subcommand, app_commands.Command)
                        command_details.append("↳ " + gen_command_str(subcommand))
                else:
                    assert isinstance(command, app_commands.Command)
                    command_details.append(gen_command_str(command))
                
                if not command_details:
                    continue
                
                value_chunks = chunk_lines(command_details, _FIELD_VALUE_LIMIT)

                for i, value in enumerate(value_chunks):
                    page_name = command.name if i == 0 else f"{command.name} (cont.)"

                    yield Page(
                        name=page_name,
                        value=value,
                        force_new_page=i != 0
                    )
        
        view = await PaginationView.create(
            interaction,
            page_generator(),
            title="Help",
            description="List of commands by category",
            items_per_page=4
        )
        await view.wait()


async def setup(bot: commands.Bot):
    await bot.add_cog(Help(bot))
