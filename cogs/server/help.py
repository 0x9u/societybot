from discord.ext import commands
from utils.categories import SERVER, SOCIETY, ORDER, OTHER
from discord import app_commands, Embed, Guild, HTTPException, Interaction, Member, SelectOption, TextChannel, User
from discord.ui import Select
from collections.abc import Callable
import logging

from utils.embeds import BRAND_COLOR
from views import PaginationView, PageGenerator, Page
from utils.peekable_iterator import PeekableIterator

_FIELD_VALUE_LIMIT = 400
ALL = "__all__"  # select values cant be empty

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
    command_str = f"`/{command.qualified_name}` - {command.description or 'no description'}"
    if (perm := next((getattr(c, "permission") for c in command.checks if hasattr(c, "permission")), None)):
        command_str += f"\n    needs `{perm.name}`"
    return command_str

def category_of(command: app_commands.Command | app_commands.Group) -> str:
    # cogs set it w/ group_extras={"category": ...}, untagged ones go in Other
    category = command.extras.get("category")
    return category if category in ORDER else OTHER

# (step, what to do), in the order a society actually needs them
TUTORIAL = [
    ("1. set up the bot (execs, once)",
     "- `/permissions add` gives exec roles access, `/permissions list` shows what each permission covers\n"
     "- `/rubric setup` links your Rubric society, `/rubric membership setup` shows the member count\n"
     "↳ for the Rubric session ID and society ID: log into Rubric, inspect element → Network, "
     "click any request to `api.hellorubric.com`, open Payload and copy `societyID` and `sessionid`\n"
     "- `/verify setup` turns on member verification\n"
     "- `/exec set_channels` picks where requests and exec notifications go (weekly clean-up digest too)\n"
     "- `/attendance form set_default` sets the Google Form for sign-ins"),
    ("2. members join",
     "- members verify with `/verify unsw_email`, `/verify unsw_rubric`, `/verify unsw_zid` or `/verify nonunsw`, "
     "one account per email\n"
     "- anyone who spends money for the society saves their bank account with `/member set_bank`"),
    ("3. plan an event",
     "- `/requests room find` finds free UNSW rooms, then `/requests room submit` asks for one; "
     "an exec's `/requests room accept` submits Arc's booking form for it\n"
     "- `/requests content submit` asks for a banner/blurb, `/requests print submit` for printing (`/requests print allowance` shows what's left)\n"
     "- `/event publish` asks for the details and puts it on Rubric\n"
     "- `/exec policies` shows the rules for each request type"),
    ("4. prepare the event",
     "- `/event prepare` sets it up for accounting. nothing can be added to an event until it's prepared\n"
     "- event IDs are Rubric's numbers, `0777` and `777` are the same event\n"
     "- it remembers when the event ends: the activity grant is due **30 days after the end**, and an event "
     "that ended over 30 days ago can't be prepared\n"
     "- `/event prepare` with `agm` marks it as your AGM (exec only), its attendance export shows who's verified. "
     "preparing again keeps its Discord event unless `create_discord_event` makes a new one\n"
     "- `offsite`, `overnight` or `alcohol` mean it needs a risk assessment (`risk_assessment` overrides that)"),
    ("5. run the event",
     "- `/event run` posts the sign-in form, QR code and a check-in button: members have to be verified, "
     "and can check in once each\n"
     "- `/event finish` closes the form and the button\n"
     "- `/event status` shows what's left, with buttons to upload the activity photo Arc's grant needs "
     "(club banner, members, the activity; PDF, PNG or JPG), the poster and the risk assessment. "
     "a new upload replaces the old one"),
    ("6. track the money",
     "- `/transactions add_expense` with the receipt: one receipt per transaction, stored smaller and in greyscale. "
     "outside an event, a receipt over 30 days old isn't kept, Arc won't take an asset grant for it\n"
     "- `/transactions add_income` records other income, set `person` if someone's holding the cash "
     "(`/transactions owing list` and `/transactions owing settle` sort it out)\n"
     "- `/transactions sync_rubric_tickets` records ticket sales as one line (`/event commit` does this too)\n"
     "- `/transactions import` loads a CSV or XLSX: this financial year only, no receipts, `Event_ID` puts rows on a prepared event"),
    ("7. claims (paying people back)",
     "- `/transactions add_expense` with `claim` files a claim with its receipt\n"
     "- an exec accepts it with `/claims accept`, then accounting transfers the money and runs `/claims pay`, "
     "which records it as a settled expense. you can't mark your own claim paid\n"
     "- `/claims reject` and `/claims delete` delete an unpaid claim's receipt\n"
     "- once paid, the receipt is dropped if the purchase was over 30 days ago and it isn't on an event. "
     "a claim on a locked event is recorded outside the event. the member still gets paid"),
    ("8. Arc grants and deadlines",
     "- **activity grant**: due 30 days after the event ends. `/event commit` with `grant_category` submits it "
     "with the stored activity photo, once per event; `/grant withdraw_activity` undoes it until Arc approves\n"
     "- **asset grant**: due 30 days after the purchase. `/grant asset` submits it for an expense with a receipt, "
     "once per purchase; `/grant list_asset` tracks them, `/grant withdraw_asset` undoes one\n"
     "- ask Arc for an extension before a deadline passes, not after\n"
     "- `/event status` shows an event's deadline and what it still needs"),
    ("9. locked events",
     "- an event that's prepared but not committed 30 days after it ends gets **locked**: no new transactions, "
     "form, check-ins, photos or activity grant\n"
     "- only two things work on it: `/event commit` (no grant options) records its transactions to the ledger "
     "then culls it, or `/event cull`. both ask before deleting anything\n"
     "- ticket sales still sync while committing, and claims on it get paid outside the event"),
    ("10. wrap it up",
     "- `/event commit` copies the event's transactions to the ledger, posts its summary, spreadsheets and receipts, "
     "and can submit the activity grant. open content requests block it\n"
     "- `/event cull` asks first, then permanently deletes the event's receipts, attendance form and responses, photos "
     "and Discord event, and drops transactions that weren't committed. committed amounts stay in the ledger, "
     "without receipts. it's blocked while a grant uses the event or a claim on it is open. export what you need first\n"
     "- `/ahegs meeting` records committee meetings for AHEGS hours, "
     "right-click a member → Apps → Remove AHEGS record to drop them"),
    ("11. automatic clean-up (daily)",
     "- receipts outside events get deleted 30 days after the purchase, unless an asset grant uses them\n"
     "- claims an exec hasn't accepted within 60 days get closed, their receipt deleted and the member told. "
     "accepted claims never get closed, they're owed\n"
     "- every Monday the exec channel gets a digest: claims waiting over 14 days, "
     "events whose activity grant closes within a week, and locked events to commit or cull"),
    ("12. stay on top of it",
     "- `/exec queue` shows everything waiting on an exec, `/exec audit` who did what\n"
     "- `/transactions budget set` and `/transactions budget view` track spending per category\n"
     "- `/grant budget` and `/grant list_funding` track your Arc grants\n"
     "- `/transactions budget report` for treasurer reports, `/transactions export_ie_spreadsheet` with `receipts` and `/ahegs export` for Arc, "
     "add `arc_format` to fill in Arc's Income & Expenditure ledger for re-affiliation"),
]

def welcome_channel(guild: Guild) -> TextChannel | None:
    # system channel is where join messages go, but can be unset or closed to the bot
    def usable(channel: TextChannel | None) -> bool:
        if channel is None:
            return False
        allowed = channel.permissions_for(guild.me)
        return allowed.send_messages and allowed.embed_links
    return next((c for c in [guild.system_channel, *guild.text_channels] if usable(c)), None)


def help_title(category: str | None) -> str:
    return "Help" + (f": {category}" if category else "")


class HelpView(PaginationView):
    """pagination with a category dropdown that rebuilds the pages from the start"""
    def __init__(self, iterator: PageGenerator, user: User | Member, inline: bool, items_per_page: int = 10, *,
                 pages_for: Callable[[str | None], PageGenerator], categories: list[str], selected: str | None,
                 **kwargs):
        super().__init__(iterator, user, inline, items_per_page, **kwargs)
        self.pages_for, self.inline, self.items_per_page, self.embed_kwargs = pages_for, inline, items_per_page, kwargs
        self.category_select: Select = Select(placeholder="jump to a category", options=[
            SelectOption(label="All", value=ALL, default=selected is None),
            *(SelectOption(label=name, value=name, default=name == selected) for name in categories)])
        self.category_select.callback = self.pick_category
        self.add_item(self.category_select)

    async def pick_category(self, interaction: Interaction):
        await interaction.response.defer()
        if self._ignore_click(interaction):
            return
        picked = self.category_select.values[0]
        category = None if picked == ALL else picked
        for option in self.category_select.options:
            option.default = option.value == picked
        async with self._turning:
            self._last = interaction
            self.generator = PeekableIterator(self.chunk_data(
                self.pages_for(category), self.items_per_page, self.inline,
                **{**self.embed_kwargs, "title": help_title(category)}))
            self.pages, self.current_page = [], 0
            await self._update_message()


class Help(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="help", description="list every command", extras={"category": SERVER})
    @app_commands.describe(category="only show one category")
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in ORDER])
    async def help(self, interaction: Interaction, category: str | None = None):
        await interaction.response.defer()

        order = ORDER
        all_commands = [c for c in self.bot.tree.get_commands() if isinstance(c, (app_commands.Command, app_commands.Group))]
        all_commands.sort(key=lambda c: (order.index(category_of(c)), c.name))

        async def page_generator(category: str | None) -> PageGenerator:
            shown = [c for c in all_commands if category is None or category_of(c) == category]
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
                    
                    command_details.append(f"`/{command.name}` - {command.description or 'no description'}")
                    for subcommand in command.walk_commands():
                        if not isinstance(subcommand, app_commands.Command):
                            continue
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
                        # overview gets its own page before the commands
                        force_new_page=i != 0 or (category is None and command is shown[0])
                    )

        categories = [name for name in order if any(category_of(c) == name for c in all_commands)]
        view = await HelpView.create(
            interaction,
            page_generator(category),
            title=help_title(category),
            description="commands by category, pick one below to jump to it",
            # 10 fields of <= ~440 chars stays under discord's 6000 char embed limit
            items_per_page=10,
            pages_for=page_generator,
            categories=categories,
            selected=category,
        )
        await view.wait()

    @commands.Cog.listener()
    async def on_guild_join(self, guild: Guild):
        if (channel := welcome_channel(guild)) is None:
            return
        try:
            await channel.send(embed=Embed(title="Thanks for adding me", color=BRAND_COLOR,
                                           description="run `/tutorial` for a quick rundown of the society stuff"))
        except HTTPException:
            logging.warning(f"Couldn't send the welcome message in {guild.id}")

    @app_commands.command(name="tutorial", description="how to run your society with the bot", extras={"category": SOCIETY})
    async def tutorial(self, interaction: Interaction):
        await interaction.response.defer()

        async def page_generator() -> PageGenerator:
            for name, value in TUTORIAL:
                yield Page(name=name, value=value)

        view = await PaginationView.create(
            interaction,
            page_generator(),
            title="Society tutorial",
            description="do these in order (`/help category:` lists every command)",
            items_per_page=2
        )
        await view.wait()


async def setup(bot: commands.Bot):
    await bot.add_cog(Help(bot))
