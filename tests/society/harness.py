"""Drive slash commands end to end without discord: fake interactions/guilds/channels, real mongo.

Usage (with the `db` fixture from conftest.py):
    bot = FakeBot(); cog = Claims(bot)
    itx = FakeInteraction(bot, user=exec_member)
    await invoke(cog.list_claims, itx, include_closed=False)
    assert "No Results" in itx.text()
"""
import fnmatch
import itertools
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable

import discord
from discord import Member, TextChannel, ForumChannel, Thread, ButtonStyle, app_commands
from discord.ext import commands
from discord.ui import Label, View, Modal, Button, TextInput, Select

_ids = itertools.count(1000)


def new_id() -> int:
    return next(_ids)


class FakeRedis:
    def __init__(self):
        self.store: dict[str, Any] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key] = value

    async def delete(self, *keys):
        return sum(self.store.pop(key, None) is not None for key in keys)

    async def scan_iter(self, match):
        for key in [k for k in self.store if fnmatch.fnmatchcase(k, match)]:
            yield key


class AllPerms(SimpleNamespace):
    # any permission flag reads as granted
    def __getattr__(self, _):
        return True


@dataclass
class Sent:
    kind: str  # "response", "followup", "edit", "channel", "modal", "message_edit"
    content: str | None = None
    embeds: list[discord.Embed] = field(default_factory=list)
    view: View | None = None
    files: list[discord.File] = field(default_factory=list)
    ephemeral: bool = False
    allowed_mentions: discord.AllowedMentions | None = None

    @property
    def embed(self) -> discord.Embed | None:
        return self.embeds[0] if self.embeds else None

    def text(self) -> str:
        parts = [self.content or ""]
        for e in self.embeds:
            parts += [e.title or "", e.description or "", e.footer.text or ""]
            parts += [f"{f.name}\n{f.value}" for f in e.fields]
        return "\n".join(p for p in parts if p)


def _sent(kind: str, kwargs: dict, content=None) -> Sent:
    content = kwargs.get("content", content)
    embeds = list(kwargs.get("embeds") or ([kwargs["embed"]] if kwargs.get("embed") else []))
    files = list(kwargs.get("files") or ([kwargs["file"]] if kwargs.get("file") else []))
    return Sent(kind, content if isinstance(content, str) or content is None else str(content), embeds,
                kwargs.get("view"), files, bool(kwargs.get("ephemeral")), kwargs.get("allowed_mentions"))


class FakeMessage:
    def __init__(self, channel: "FakeTextChannel | None", sent: Sent, log: list[Sent] | None = None):
        self.id = new_id()
        self.channel = channel
        self.sent = sent
        self.log = log if log is not None else []
        self.guild = getattr(channel, "guild", None)
        self.jump_url = f"https://discord.com/channels/1/{getattr(channel, 'id', 0)}/{self.id}"
        self.attachments: list = []
        self.reactions: list = []
        self.deleted = False
        self.content = sent.content
        self.embeds = sent.embeds
        self.thread: FakeThread | None = None

    async def edit(self, **kwargs):
        s = _sent("message_edit", kwargs)
        self.log.append(s)
        if "content" in kwargs:
            self.content = kwargs["content"]
        if "embed" in kwargs or "embeds" in kwargs:
            self.embeds = s.embeds
        if isinstance(view := kwargs.get("view"), View):
            view.stop()  # nobody clicks views added by an edit (e.g. pagination), don't wait for their timeout
        return self

    async def delete(self, *_, **__):
        self.deleted = True

    async def add_reaction(self, emoji):
        self.reactions.append(emoji)

    async def create_thread(self, *, name: str, **_):
        self.thread = FakeThread(self.guild, name=name, parent=self.channel)
        return self.thread

    async def pin(self, *_, **__):
        pass


class _ChannelMixin:
    """Shared fake behaviour; mixed into real discord channel classes so isinstance checks pass."""
    def _setup(self, guild, name: str, id: int | None = None):
        self.id = id or new_id()
        self.name = name
        self.guild = guild
        self.sent: list[Sent] = []
        self.messages: dict[int, FakeMessage] = {}
        self.threads_made: list[FakeThread] = []
        if guild is not None:
            guild.channels_by_id[self.id] = self

    @property
    def mention(self):
        return f"<#{self.id}>"

    @property
    def jump_url(self):
        return f"https://discord.com/channels/1/{self.id}"

    def permissions_for(self, _):
        return AllPerms()

    async def send(self, content=None, **kwargs):
        s = _sent("channel", kwargs, content)
        self.sent.append(s)
        msg = FakeMessage(self, s, self.sent)  # type: ignore[arg-type]
        self.messages[msg.id] = msg
        return msg

    async def fetch_message(self, message_id: int):
        if message_id not in self.messages:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
        return self.messages[message_id]

    def get_partial_message(self, message_id: int):
        return self.messages.get(message_id) or FakeMessage(self, Sent("channel"), self.sent)  # type: ignore[arg-type]

    async def create_thread(self, *, name: str, **kwargs):
        thread = FakeThread(self.guild, name=name, parent=self)
        self.threads_made.append(thread)
        if "content" in kwargs or "embed" in kwargs:
            await thread.send(**kwargs)
        return thread

    async def create_webhook(self, **_):
        raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "no webhooks in tests")

    async def webhooks(self):
        return []

    def __repr__(self):
        return f"<{type(self).__name__} {self.name} {self.id}>"


class FakeTextChannel(_ChannelMixin, TextChannel):
    def __init__(self, guild=None, name="general", id=None):
        self._setup(guild, name, id)


class FakeThread(_ChannelMixin, Thread):
    parent = None  # shadows Thread's read-only property
    archived = False

    def __init__(self, guild=None, name="thread", parent=None, id=None):
        self._setup(guild, name, id)
        self.parent = parent

    async def edit(self, **_):
        return self


class FakeForumChannel(_ChannelMixin, ForumChannel):
    def __init__(self, guild=None, name="forum", id=None):
        self._setup(guild, name, id)

    @property
    def available_tags(self):
        return []

    async def create_thread(self, *, name: str, **kwargs):
        thread = FakeThread(self.guild, name=name, parent=self)
        self.threads_made.append(thread)
        message = await thread.send(**{k: v for k, v in kwargs.items() if k in ("content", "embed", "embeds", "file", "files", "view", "allowed_mentions")})
        return SimpleNamespace(thread=thread, message=message)


class FakeRole:
    def __init__(self, guild, name="role", id=None):
        self.id = id or new_id()
        self.name = name
        self.guild = guild
        self.members: list = []
        self.mentionable = True
        if guild is not None:
            guild.roles_by_id[self.id] = self

    @property
    def mention(self):
        return f"<@&{self.id}>"


class FakeMember(Member):
    id = 0  # shadows Member's read-only properties
    name = ""
    display_name = ""
    global_name = ""
    nick = None
    bot = False

    def __init__(self, guild=None, name="member", id=None, roles=(), admin=False):
        self.id = id or new_id()
        self.name = self.display_name = self.global_name = name
        self.guild = guild
        self._fake_roles = list(roles)
        self._admin = admin
        self.dms: list[Sent] = []
        if guild is not None:
            guild.members_by_id[self.id] = self
            for role in roles:
                role.members.append(self)

    @property
    def roles(self):
        return self._fake_roles

    @property
    def guild_permissions(self):
        return AllPerms(administrator=self._admin) if self._admin else SimpleNamespace(
            administrator=False, manage_guild=False, manage_roles=False, manage_messages=False,
            mention_everyone=False, ban_members=False, kick_members=False)

    @property
    def mention(self):
        return f"<@{self.id}>"

    @property
    def display_avatar(self):
        return SimpleNamespace(url="https://cdn.discordapp.com/embed/avatars/0.png")

    avatar = display_avatar

    def __str__(self):
        return self.name

    def __repr__(self):
        return f"<FakeMember {self.name} {self.id}>"

    def __eq__(self, other):
        return getattr(other, "id", None) == self.id

    def __hash__(self):
        return hash(self.id)

    async def send(self, content=None, **kwargs):
        s = _sent("dm", kwargs, content)
        self.dms.append(s)
        return FakeMessage(None, s, self.dms)

    async def add_roles(self, *roles, **_):
        for role in roles:
            if role not in self._fake_roles:
                self._fake_roles.append(role)

    async def remove_roles(self, *roles, **_):
        self._fake_roles = [r for r in self._fake_roles if r not in roles]


class FakeGuild:
    def __init__(self, name="Test Society", id=None):
        self.id = id or new_id()
        self.name = name
        self.members_by_id: dict[int, FakeMember] = {}
        self.roles_by_id: dict[int, FakeRole] = {}
        self.channels_by_id: dict[int, Any] = {}
        self.scheduled_events: dict[int, Any] = {}
        self.me = FakeMember(self, name="SocietyBot", admin=True)
        self.me.bot = True
        self.default_role = FakeRole(self, "@everyone", id=self.id)
        self.member_count = 0
        self.icon = None

    @property
    def members(self):
        return list(self.members_by_id.values())

    @property
    def roles(self):
        return list(self.roles_by_id.values())

    @property
    def channels(self):
        return list(self.channels_by_id.values())

    text_channels = channels

    def get_member(self, uid):
        return self.members_by_id.get(uid)

    async def fetch_member(self, uid):
        if uid not in self.members_by_id:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Member")
        return self.members_by_id[uid]

    def get_role(self, rid):
        return self.roles_by_id.get(rid)

    async def fetch_role(self, rid):
        if rid not in self.roles_by_id:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Role")
        return self.roles_by_id[rid]

    def get_channel(self, cid):
        return self.channels_by_id.get(cid)

    get_channel_or_thread = get_channel
    get_thread = get_channel

    async def fetch_channel(self, cid):
        if cid not in self.channels_by_id:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")
        return self.channels_by_id[cid]

    async def create_scheduled_event(self, *, name, **kwargs):
        event = SimpleNamespace(id=new_id(), name=name, guild=self, url=f"https://discord.com/events/{self.id}/x", **kwargs)
        self.scheduled_events[event.id] = event
        return event

    async def fetch_scheduled_event(self, eid, **_):
        if eid not in self.scheduled_events:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Event")
        return self.scheduled_events[eid]

    def get_scheduled_event(self, eid):
        return self.scheduled_events.get(eid)

    async def create_role(self, *, name="role", **_):
        return FakeRole(self, name)


class FakeBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=discord.Intents.default())
        self.guilds_by_id: dict[int, FakeGuild] = {}
        self._fake_user = FakeMember(None, name="SocietyBot")
        self._fake_user.bot = True

    @property
    def user(self):  # type: ignore[override]
        return self._fake_user

    @property
    def guilds(self):  # type: ignore[override]
        return list(self.guilds_by_id.values())

    def add_guild(self, guild: FakeGuild) -> FakeGuild:
        self.guilds_by_id[guild.id] = guild
        return guild

    def get_guild(self, gid):  # type: ignore[override]
        return self.guilds_by_id.get(gid)

    def get_channel(self, cid):  # type: ignore[override]
        for g in self.guilds_by_id.values():
            if cid in g.channels_by_id:
                return g.channels_by_id[cid]
        return None

    async def fetch_channel(self, cid):  # type: ignore[override]
        if (channel := self.get_channel(cid)) is None:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")
        return channel

    def get_user(self, uid):  # type: ignore[override]
        for g in self.guilds_by_id.values():
            if uid in g.members_by_id:
                return g.members_by_id[uid]
        return None

    async def fetch_user(self, uid):  # type: ignore[override]
        if (user := self.get_user(uid)) is None:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown User")
        return user

    async def is_owner(self, user):  # type: ignore[override]
        return False


def auto_view(view: View, itx: "FakeInteraction") -> str | None:
    """Default reaction to a view: label of the button to press, or None to just stop the view."""
    from views.pagination import PaginationView
    if isinstance(view, PaginationView):
        return None
    for item in view.children:
        if isinstance(item, Button) and not item.disabled and item.style in (ButtonStyle.green, ButtonStyle.primary):
            return item.label
    return None


class _Response:
    def __init__(self, itx: "FakeInteraction"):
        self.itx = itx
        self._done = False

    def is_done(self):
        return self._done

    async def defer(self, *_, ephemeral: bool = False, thinking: bool = False, **__):
        self._done = True
        self.itx.deferred_ephemeral = ephemeral

    async def send_message(self, content=None, **kwargs):
        assert not self._done, "responded twice to one interaction"
        self._done = True
        s = _sent("response", kwargs, content)
        self.itx.log.append(s)
        self.itx.original = FakeMessage(self.itx.channel, s, self.itx.log)
        await self.itx._handle_view(s.view)

    async def edit_message(self, **kwargs):
        self._done = True
        self.itx.log.append(_sent("edit", kwargs))

    async def send_modal(self, modal: Modal):
        assert not self._done, "send_modal after responding"
        self._done = True
        self.itx.log.append(Sent("modal", content=modal.title))
        await self.itx._submit_modal(modal)


class _Followup:
    def __init__(self, itx: "FakeInteraction"):
        self.itx = itx

    async def send(self, content=None, **kwargs):
        assert self.itx.response.is_done(), "followup before responding/deferring"
        s = _sent("followup", kwargs, content)
        s.ephemeral = s.ephemeral or self.itx.deferred_ephemeral
        self.itx.log.append(s)
        msg = FakeMessage(self.itx.channel, s, self.itx.log)
        await self.itx._handle_view(s.view)
        return msg


class FakeInteraction:
    """Records everything the command sends in `log`. Views and modals are answered automatically:
    - modal_values: {label or custom_id: value} typed into the next modal(s); missing inputs keep their default
    - press: list of button labels to press, in order, for the views that get sent; falls back to `auto_view`
    - select: {custom_id or placeholder: [values]} picked in selects before pressing
    """
    def __init__(self, bot: FakeBot, user: FakeMember, guild: FakeGuild | None = None, channel=None,
                 modal_values: dict[str, str] | None = None, press: list[str | None] | None = None,
                 select: dict[str, list[str]] | None = None, log: list[Sent] | None = None):
        self.client = bot
        self.user = user
        self.guild = guild if guild is not None else getattr(user, "guild", None)
        self.guild_id = self.guild.id if self.guild else None
        self.channel = channel or (FakeTextChannel(self.guild) if self.guild else None)
        self.channel_id = getattr(self.channel, "id", None)
        self.id = new_id()
        self.created_at = discord.utils.utcnow()
        self.log: list[Sent] = log if log is not None else []
        self.modal_values = modal_values or {}
        self.press = press if press is not None else []
        self.select = select or {}
        self.deferred_ephemeral = False
        self.original: FakeMessage | None = None
        self.response = _Response(self)
        self.followup = _Followup(self)
        self.command = None
        self.extras: dict = {}
        self.locale = discord.Locale.british_english
        self.app_permissions = discord.Permissions.all()
        self.message = None
        self.data: dict = {}

    def child(self) -> "FakeInteraction":
        # the interaction from a button press / modal submit, same user and log
        return FakeInteraction(self.client, self.user, self.guild, self.channel, self.modal_values,
                               self.press, self.select, self.log)

    async def original_response(self):
        return self.original or FakeMessage(self.channel, Sent("response"), self.log)

    async def edit_original_response(self, **kwargs):
        self.log.append(_sent("edit", kwargs))
        return await self.original_response()

    async def delete_original_response(self):
        pass

    # --- assertions helpers ---
    def text(self) -> str:
        return "\n".join(s.text() for s in self.log)

    @property
    def last(self) -> Sent:
        return self.log[-1]

    def files(self) -> list[discord.File]:
        return [f for s in self.log for f in s.files]

    # --- views & modals ---
    async def _handle_view(self, view: View | None):
        if view is None or view is discord.utils.MISSING:
            return
        for item in view.children:
            if isinstance(item, Select):
                key = next((k for k in (item.custom_id, item.placeholder) if k in self.select), None)
                if key is not None:
                    item._values = self.select[key]  # type: ignore[attr-defined]
                    sub = self.child()
                    if hasattr(item, "_selected_values"):
                        pass
                    await item.callback(sub)
        label = self.press.pop(0) if self.press else auto_view(view, self)
        if label is not None:
            button = next((i for i in view.children if isinstance(i, Button) and i.label == label), None)
            assert button is not None, f"no button {label!r} in {[getattr(i, 'label', None) for i in view.children]}"
            sub = self.child()
            if await view.interaction_check(sub):  # type: ignore[arg-type]
                await button.callback(sub)  # type: ignore[arg-type]
        if not view.is_finished():
            view.stop()

    async def _submit_modal(self, modal: Modal):
        for item in modal.children:
            if isinstance(item, TextInput):
                value = self.modal_values.get(item.label, self.modal_values.get(item.custom_id))
                if value is None:
                    value = item.default or ""
                item._value = value  # type: ignore[attr-defined]
            elif isinstance(item, Label) and isinstance(item.component, Select):
                select = item.component
                default = next((o.value for o in select.options if o.default), None)
                chosen = self.modal_values.get(item.text, self.modal_values.get(select.custom_id, default))
                select._values = [chosen] if chosen is not None else []  # type: ignore[attr-defined]
            elif isinstance(item, Label) and isinstance(item.component, discord.ui.FileUpload):
                item.component._values = [self.modal_values[item.component.custom_id]]  # type: ignore[attr-defined]
        sub = self.child()
        await modal.on_submit(sub)  # type: ignore[arg-type]
        if not modal.is_finished():
            modal.stop()


def transactions_cog(soc):
    # one per bot, it registers its context menu on the bot's tree
    from cogs.society.transactions import Transactions
    if not hasattr(soc, "transactions"):
        soc.transactions = Transactions(soc.bot)
    return soc.transactions


async def invoke_modal(command, itx: FakeInteraction, fields: set[str], **kwargs):
    """invoke, with the options named in fields typed into the command's modal instead."""
    itx.modal_values = {k: str(v) for k, v in kwargs.items() if k in fields}
    return await invoke(command, itx, **{k: v for k, v in kwargs.items() if k not in fields})


async def invoke(command: app_commands.Command | app_commands.ContextMenu, itx: FakeInteraction, *args, **kwargs):
    """Run a cog's slash command like discord would: checks first (permissions, guild_only), then the callback."""
    itx.command = command  # type: ignore[assignment]
    if not await command._check_can_run(itx):  # type: ignore[arg-type]
        raise app_commands.CheckFailure(f"{command.name} check failed")
    binding = getattr(command, "binding", None)
    if isinstance(command, app_commands.ContextMenu):
        return await command._callback(itx, *args)  # type: ignore[call-arg]
    if binding is not None:
        return await command.callback(binding, itx, *args, **kwargs)  # type: ignore[arg-type]
    return await command.callback(itx, *args, **kwargs)  # type: ignore[call-arg]


def society_guild(bot: FakeBot) -> SimpleNamespace:
    """A guild with an exec (every society permission), a treasurer, a regular member and the channels the bot posts to."""
    guild = bot.add_guild(FakeGuild())
    exec_role, member_role = FakeRole(guild, "Exec"), FakeRole(guild, "Member")
    return SimpleNamespace(
        guild=guild, exec_role=exec_role, member_role=member_role,
        exec=FakeMember(guild, "Exec Ash", roles=[exec_role]),
        admin=FakeMember(guild, "Admin Bo", admin=True),
        member=FakeMember(guild, "Member Cy", roles=[member_role]),
        exec_channel=FakeTextChannel(guild, "exec"),
        events_channel=FakeForumChannel(guild, "events"),
        general=FakeTextChannel(guild, "general"),
    )


async def grant(guild: FakeGuild, role: FakeRole, *permissions):
    from database import database
    for permission in permissions:
        await database.misc.add_permission_to_role(guild.id, role.id, permission)


Factory = Callable[..., FakeInteraction]
