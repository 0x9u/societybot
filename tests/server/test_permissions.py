import asyncio
from types import SimpleNamespace

from discord import Member

from database import Permission, MiscConfig, database
from utils.permissions import user_has_permission, has_permission, can_end_game, PermissionError


class FakeMember(Member):
    id = 0  # shadow Member's read-only id property

    def __init__(self, uid, role_ids=(), admin=False, manage=False):
        self.id = uid
        self._roles = [SimpleNamespace(id=r) for r in role_ids]
        self._perms = SimpleNamespace(administrator=admin, manage_guild=manage)

    @property
    def roles(self):
        return self._roles

    @property
    def guild_permissions(self):
        return self._perms


def interaction(user, guild=True, owner=False):
    async def is_owner(_):
        return owner
    return SimpleNamespace(user=user, guild=SimpleNamespace(id=9) if guild else None,
                           client=SimpleNamespace(is_owner=is_owner))


def with_config(fn):
    # role 10 has the rubric permission
    async def get_by_id(gid):
        return MiscConfig(_id=gid, permissions={"10": [Permission.RUBRIC]})
    real = database.misc.get_by_id
    database.misc.get_by_id = get_by_id
    try:
        fn()
    finally:
        database.misc.get_by_id = real


def test_user_has_permission():
    check = lambda i, p=Permission.RUBRIC: asyncio.run(user_has_permission(i, p))  # type: ignore[arg-type]

    def run():
        assert check(interaction(FakeMember(1, [10])))
        assert not check(interaction(FakeMember(1, [10])), Permission.EXEC)
        assert not check(interaction(FakeMember(1, [11])))
        assert check(interaction(FakeMember(1, admin=True)))
        assert check(interaction(FakeMember(1), owner=True))
        assert not check(interaction(FakeMember(1, [10]), guild=False))
        assert not check(interaction(SimpleNamespace(id=1)))  # a User in DMs, not a Member
    with_config(run)


def test_has_permission_check_raises():
    @has_permission(Permission.RUBRIC)
    async def cmd(_): ...
    predicate = cmd.__discord_app_commands_checks__[0]  # type: ignore[attr-defined]

    def raises(i):
        try:
            asyncio.run(predicate(i))
        except PermissionError:
            return True
        return False

    def run():
        assert asyncio.run(predicate(interaction(FakeMember(1, [10]))))
        assert raises(interaction(FakeMember(1, [11])))
        assert raises(interaction(FakeMember(1, [10]), guild=False))
    with_config(run)


def test_may_change_only_what_you_have():
    from cogs.server.permissions import may_change

    def check(user, permission, removing=False):
        i = interaction(user)
        sent = []
        async def send(**kw):
            sent.append(kw)
        i.followup = SimpleNamespace(send=send)
        allowed = asyncio.run(may_change(i, permission, "do it", removing))  # type: ignore[arg-type]
        assert allowed != bool(sent)  # refusals always say why
        return allowed

    def run():
        assert check(FakeMember(1, [10]), Permission.RUBRIC)          # has it
        assert not check(FakeMember(1, [10]), Permission.VERIFY)      # doesn't have it
        assert not check(FakeMember(1, [10]), Permission.PERMISSION)  # admins only
        assert check(FakeMember(1, admin=True), Permission.VERIFY)
        assert check(FakeMember(1, admin=True), Permission.PERMISSION)
        assert check(FakeMember(1, [10]), Permission.VERIFY, removing=True)           # removing is fine
        assert not check(FakeMember(1, [10]), Permission.PERMISSION, removing=True)  # still admins only
    with_config(run)


def test_can_end_game():
    assert can_end_game(interaction(FakeMember(5)), 5)  # type: ignore[arg-type]
    assert can_end_game(interaction(FakeMember(6, manage=True)), 5)  # type: ignore[arg-type]
    assert not can_end_game(interaction(FakeMember(6)), 5)  # type: ignore[arg-type]
    assert not can_end_game(interaction(SimpleNamespace(id=6)), 5)  # type: ignore[arg-type]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
