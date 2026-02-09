from discord.ext import commands
from discord import app_commands, Interaction

from views import PaginationView, PageData, Page

class Help(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="help", description="Display help information for all commands")
    async def help(self, interaction: Interaction):
        await interaction.response.defer()

        data: PageData = []

        for cog_name, cog in self.bot.cogs.items():
            commands_list = cog.get_app_commands()
            if not commands_list:
                continue

            cog_details : list[str] = []
            
            for command in commands_list:
                if isinstance(command, app_commands.Group):
                    subcommands = "\n".join(
                        f"  ↳ `/{command.name} {subcommand.name}` - {subcommand.description or 'No description'}"
                        for subcommand in command.commands
                    )
                    cog_details.append(
                        f"`/{command.name}` - {command.description or 'No description'}\n{subcommands}")
                else:
                    cog_details.append(
                        f"`/{command.name}` - {command.description or 'No description'}")

            if cog_details:
                data.append(Page(name=cog_name, value="\n".join(cog_details)))

        view = await PaginationView.create(data, interaction, title="Help", description="List of commands by category")
        await view.wait()


async def setup(bot: commands.Bot):
    await bot.add_cog(Help(bot))
