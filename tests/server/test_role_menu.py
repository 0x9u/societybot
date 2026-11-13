import asyncio
from types import SimpleNamespace

from discord import PartialEmoji, Permissions

from database import database, MiscConfig
from database.misc import RoleMenu
from cogs.server.server_utils import ServerUtils, DANGEROUS_PERMISSIONS


def test_emoji_keys_match_reactions():
    # what /role_menu_add stores must equal str(payload.emoji) on a reaction
    assert str(PartialEmoji.from_str("✅")) == str(PartialEmoji(name="✅"))
    assert str(PartialEmoji.from_str("<:uwu:123>")) == str(PartialEmoji(name="uwu", id=123))
    assert str(PartialEmoji.from_str("<a:spin:5>")) == str(PartialEmoji(name="spin", id=5, animated=True))


def test_dangerous_roles_blocked():
    assert Permissions(ban_members=True).value & DANGEROUS_PERMISSIONS.value
    assert not Permissions(send_messages=True, add_reactions=True).value & DANGEROUS_PERMISSIONS.value


def test_reaction_toggles_role():
    role = SimpleNamespace(id=7, permissions=Permissions(send_messages=True))
    changes = []

    class FakeMember:
        bot = False
        async def add_roles(self, r, reason):
            changes.append(("add", r.id))
        async def remove_roles(self, r, reason):
            changes.append(("remove", r.id))

    member = FakeMember()
    guild = SimpleNamespace(get_role=lambda i: role if i == 7 else None, get_member=lambda i: member)
    bot = SimpleNamespace(user=SimpleNamespace(id=1), get_guild=lambda i: guild)
    config = MiscConfig(_id=9, role_menus={"55": RoleMenu(channel_id=3, title="Roles", roles={"✅": 7})})

    async def fake_get(oid):
        return config
    real_get = database.misc.get_by_id
    database.misc.get_by_id = fake_get
    try:
        cog = ServerUtils(bot)  # type: ignore[arg-type]
        payload = lambda emoji, user=2, message=55: SimpleNamespace(
            guild_id=9, user_id=user, message_id=message, emoji=PartialEmoji(name=emoji), member=None)
        asyncio.run(cog.toggle_menu_role(payload("✅"), add=True))
        asyncio.run(cog.toggle_menu_role(payload("✅"), add=False))
        asyncio.run(cog.toggle_menu_role(payload("❌"), add=True))  # not on the menu
        asyncio.run(cog.toggle_menu_role(payload("✅", message=56), add=True))  # not a menu
        asyncio.run(cog.toggle_menu_role(payload("✅", user=1), add=True))  # the bot's own reaction
    finally:
        database.misc.get_by_id = real_get
    assert changes == [("add", 7), ("remove", 7)]


def test_rainbow_colours_cycle_daily():
    from cogs.server.server_utils import rainbow_colour, RAINBOW_STEPS
    colours = [rainbow_colour(h).value for h in range(RAINBOW_STEPS)]
    assert len(set(colours)) == RAINBOW_STEPS  # a new colour every hour
    assert rainbow_colour(RAINBOW_STEPS).value == colours[0]  # loops after a day
    assert all(c > 0 for c in colours)  # 0 would mean "no colour" to discord


def test_honeypot_bans_only_untrusted_posters():
    from discord import Member, MessageType
    from cogs.server.server_utils import ServerUtils

    banned = []

    class FakeMember(Member):
        id = 0  # shadows Member.id, a read only property in newer discord.py

        def __init__(self, uid, manage=False, bot=False):
            self.id, self._manage, self._bot = uid, manage, bot

        @property
        def bot(self):
            return self._bot

        async def ban(self, reason, delete_message_seconds):
            banned.append((self.id, delete_message_seconds))

    class Channel:
        def __init__(self, cid):
            self.id = cid

        def permissions_for(self, member):
            return SimpleNamespace(administrator=False, manage_messages=member._manage)

    async def owner_check(user):
        return False

    async def config(gid):
        return MiscConfig(_id=gid, honeypot_channel_id=5)

    real_get = database.misc.get_by_id
    database.misc.get_by_id = config
    try:
        cog = ServerUtils(SimpleNamespace(is_owner=owner_check))  # type: ignore[arg-type]
        post = lambda member, channel: asyncio.run(cog.on_message(SimpleNamespace(
            guild=SimpleNamespace(id=9), author=member, channel=Channel(channel), type=MessageType.default)))
        post(FakeMember(1), 5)                 # spam bot posts in the honeypot
        post(FakeMember(2), 6)                 # someone posts elsewhere
        post(FakeMember(3, manage=True), 5)    # a mod updates the warning
        post(FakeMember(4, bot=True), 5)       # another bot
    finally:
        database.misc.get_by_id = real_get
    assert banned == [(1, 3600)]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
