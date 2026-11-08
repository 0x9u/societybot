from discord.ext import commands
from utils.categories import SERVER, SOCIETY, ORDER, OTHER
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

def category_of(command: app_commands.Command | app_commands.Group) -> str:
    # cogs set it with group_extras={"category": ...}, untagged ones land in Other
    category = command.extras.get("category")
    return category if category in ORDER else OTHER

# (step, what to do), in the order a society actually needs them
TUTORIAL = [
    ("1. Set up the bot (execs, once)",
     "`/permissions add` gives exec roles access, `/permissions list` shows what each permission covers\n"
     "`/rubric setup` links your Rubric society, `/rubric setup_membership` shows the member count\n"
     "↳ To get the Rubric session ID and society ID: log into Rubric, open inspect element → Network, "
     "click any request to `api.hellorubric.com`, open Payload and copy the `societyID` and `sessionid` values\n"
     "`/verify setup` turns on member verification\n"
     "`/exec set_channels` picks where requests and exec notifications go\n"
     "`/attendance set_default_form` sets the Google Form used for sign-ins"),
    ("2. Members join",
     "Members verify with `/verify unsw_email`, `/verify unsw_rubric`, `/verify unsw_zid` or `/verify nonunsw`\n"
     "Anyone who spends money for the society saves their bank account with `/claims bank_details`"),
    ("3. Plan an event",
     "`/requests find_rooms` finds free UNSW rooms, then `/requests room_booking` asks for one; "
     "an exec's `/requests room_accept` submits Arc's booking form for it\n"
     "`/requests content` asks for a banner/blurb, `/requests print` for printing (`/requests print_allowance` shows what's left)\n"
     "`/rubric publish_event` puts it on Rubric, `/society prepare_event` sets it up for accounting\n"
     "`/exec policies` shows the rules for each request type"),
    ("4. Run the event",
     "`/attendance run_event` posts the sign-in form and QR code\n"
     "`/attendance run_agm` does the same for your AGM"),
    ("5. Track the money",
     "`/transactions add_expense` with the receipt, or `/claims submit` to be paid back\n"
     "`/claims pay` marks a claim reimbursed, `/transactions sync_rubric_tickets` records ticket sales\n"
     "`/transactions list_owing` and `/transactions settle_owing` sort out who owes who\n"
     "`/transactions asset_grant` sends Arc's asset grant for an equipment/merch/publication purchase, "
     "`/transactions asset_grants` tracks them"),
    ("6. Wrap it up",
     "`/society commit_event` copies the event's transactions to the ledger, and with `grant_category` + `photo` "
     "submits Arc's activity grant (once; `/society withdraw_grant` until Arc approves it)\n"
     "`/society event_status` shows where each event is at: running, committed, waiting on its activity grant\n"
     "`/requests content_grant` notes whether the Arc grant was submitted\n"
     "`/ahegs meeting` records committee meetings for AHEGS hours, "
     "right-click a member → Apps → Remove AHEGS record to drop them"),
    ("7. Stay on top of it",
     "`/exec queue` shows everything waiting on an exec, `/exec audit` who did what\n"
     "`/transactions set_budget` and `/transactions budget` track spending per category\n"
     "`/transactions grant_budget` and `/rubric grants` track your Arc grants\n"
     "`/transactions report` for treasurer reports, `/transactions export_audit` and `/ahegs export` for Arc"),
]

class Help(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="help", description="Display help information for all commands", extras={"category": SERVER})
    @app_commands.describe(category="Only show one category")
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in ORDER])
    async def help(self, interaction: Interaction, category: str | None = None):
        await interaction.response.defer()

        order = ORDER
        all_commands = [c for c in self.bot.tree.get_commands() if isinstance(c, (app_commands.Command, app_commands.Group))]
        all_commands.sort(key=lambda c: (order.index(category_of(c)), c.name))
        shown = [c for c in all_commands if category is None or category_of(c) == category]

        async def page_generator() -> PageGenerator:
            if category is None:
                for name in order:
                    names = [f"`/{c.name}`" for c in all_commands if category_of(c) == name]
                    if names:
                        yield Page(name=name, value=", ".join(names))
            for command in shown:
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
                    page_name = f"{category_of(command)} › {command.name}" + (" (cont.)" if i else "")

                    yield Page(
                        name=page_name,
                        value=value,
                        # the overview gets its own page before the commands
                        force_new_page=i != 0 or (category is None and command is shown[0])
                    )

        view = await PaginationView.create(
            interaction,
            page_generator(),
            title="Help" + (f": {category}" if category else ""),
            description="Commands by category, use `/help category:` to jump to one",
            # 10 fields of <= ~440 chars stays under discord's 6000 char embed limit
            items_per_page=10
        )
        await view.wait()

    @app_commands.command(name="tutorial", description="A rundown of how to run your society with the bot", extras={"category": SOCIETY})
    async def tutorial(self, interaction: Interaction):
        await interaction.response.defer()

        async def page_generator() -> PageGenerator:
            for name, value in TUTORIAL:
                yield Page(name=name, value=value)

        view = await PaginationView.create(
            interaction,
            page_generator(),
            title="Society tutorial",
            description="Follow these steps in order, `/help category:` lists every command",
            items_per_page=2
        )
        await view.wait()


async def setup(bot: commands.Bot):
    await bot.add_cog(Help(bot))
