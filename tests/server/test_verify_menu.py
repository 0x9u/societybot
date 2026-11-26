from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import ButtonStyle

from cogs.server.verify import CANCEL_LABEL, METHODS, NO_MATCHING_MEMBERSHIP, Verify, VerifyMenu
from database import database, VerifiedUser, VerifyConfig
from database.verify import VerifyDatabase, VerifyNonOTPConfig
from modals.verify import NonUNSWForm, UNSWForm
from tests.society.harness import FakeBot, FakeGuild, FakeInteraction, FakeMember, FakeTextChannel, invoke
from utils.permissions import PermissionError


@pytest.fixture
def config(monkeypatch) -> VerifyConfig:
    config = VerifyConfig(_id=1, approval_channel_id=2, verify_role_id=3)

    async def set_menu(_, channel_id, message_id):
        config.menu_channel_id, config.menu_message_id = channel_id, message_id

    async def set_method_enabled(_, method, enabled):
        config.disabled_methods = [m for m in config.disabled_methods if m != method] + ([] if enabled else [method])

    monkeypatch.setattr(database, "verify", SimpleNamespace(
        get_by_id=AsyncMock(return_value=config),
        get_settings=AsyncMock(return_value=config),
        get_verified_user_by_id=AsyncMock(return_value=None),
        get_non_otp_by_id=AsyncMock(return_value=None),
        delete_non_otp_by_id=AsyncMock(return_value=True),
        set_menu=set_menu,
        set_method_enabled=set_method_enabled,
    ), raising=False)
    monkeypatch.setattr(database, "rubrics", SimpleNamespace(get_by_id=AsyncMock(return_value=object())), raising=False)
    monkeypatch.setattr(database, "misc", SimpleNamespace(get_by_id=AsyncMock(return_value=None)), raising=False)
    return config


@pytest.fixture
def cog() -> Verify:
    return Verify(FakeBot())


def itx(admin=True, **kwargs) -> FakeInteraction:
    guild = FakeGuild()
    return FakeInteraction(FakeBot(), FakeMember(guild, admin=admin), guild, **kwargs)


def use_channels(cog: Verify, *channels: FakeTextChannel):
    by_id = {c.id: c for c in channels}
    cog.bot.get_partial_messageable = lambda channel_id: by_id[channel_id]  # type: ignore[method-assign,assignment,return-value]


async def test_menu_is_public_in_the_chosen_channel_and_greys_out_disabled_methods(cog, config):
    config.disabled_methods = ["nonunsw", "unsw_zid"]
    interaction = itx()
    channel = FakeTextChannel(interaction.guild, "verify")
    await invoke(cog.menu, interaction, channel)

    assert interaction.last.ephemeral and "posted" in interaction.text()
    posted = channel.sent[-1]
    assert not posted.ephemeral and posted.view.is_persistent()
    buttons = {b.label: b for b in posted.view.children}
    assert list(buttons) == [*METHODS.values(), CANCEL_LABEL]
    for method, label in METHODS.items():
        off = method in config.disabled_methods
        assert buttons[label].disabled == off
        assert buttons[label].style == (ButtonStyle.secondary if off else ButtonStyle.primary)
    assert buttons[CANCEL_LABEL].disabled  # goes off with non-UNSW


async def test_only_the_verify_permission_can_post_or_toggle(cog, config):
    for command, args in ((cog.menu, (FakeTextChannel(FakeGuild()),)), (cog.set_method, ("nonunsw", False))):
        with pytest.raises(PermissionError):
            await invoke(command, itx(admin=False), *args)


async def test_posting_again_moves_the_menu(cog, config):
    interaction = itx()
    first, second = FakeTextChannel(interaction.guild, "a"), FakeTextChannel(interaction.guild, "b")
    use_channels(cog, first, second)
    await invoke(cog.menu, interaction, first)
    old = next(iter(first.messages.values()))

    await invoke(cog.menu, itx(), second)
    assert old.deleted and config.menu_channel_id == second.id


async def test_toggling_greys_out_the_posted_menu(cog, config):
    interaction = itx()
    channel = FakeTextChannel(interaction.guild, "verify")
    use_channels(cog, channel)
    await invoke(cog.menu, interaction, channel)

    await invoke(cog.set_method, itx(), "nonunsw", False)
    edited = channel.sent[-1]
    assert edited.kind == "message_edit"
    assert next(b for b in edited.view.children if b.label == METHODS["nonunsw"]).disabled


async def test_toggle_still_saves_when_the_menu_is_gone(cog, config):
    config.menu_channel_id, config.menu_message_id = 1, 2
    gone = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
    message = MagicMock(edit=AsyncMock(side_effect=gone))
    cog.bot.get_partial_messageable = lambda _: MagicMock(get_partial_message=lambda _: message)
    interaction = itx()
    await invoke(cog.set_method, interaction, "nonunsw", False)

    assert config.disabled_methods == ["nonunsw"]
    assert "/verify menu" in interaction.text() and interaction.last.ephemeral


@pytest.mark.parametrize("method,args", [("unsw_email", ()), ("nonunsw", ()), ("unsw_zid", ()), ("unsw_rubric", ("1", "0412345678"))])
async def test_disabled_method_is_refused_from_slash_command(cog, config, method, args):
    config.disabled_methods = [method]
    interaction = itx()
    await invoke(getattr(cog, method), interaction, *args)

    assert [s.kind for s in interaction.log if s.kind == "modal"] == []
    assert "is off here" in interaction.text() and interaction.last.ephemeral


async def test_rubric_button_asks_for_details_then_replies_privately(cog, config, monkeypatch):
    find = AsyncMock(return_value=None)
    monkeypatch.setattr(Verify, "_Verify__find_membership", find)
    interaction = itx(press=["Rubric (membership ID)"], modal_values={"membership ID": "123", "phone number": "0412345678"})
    await interaction._handle_view(VerifyMenu(cog, []))

    find.assert_awaited_once()
    assert NO_MATCHING_MEMBERSHIP in interaction.text() and interaction.last.ephemeral


async def test_button_shares_the_commands_cooldown(cog, config):
    first = itx(press=["UNSW email"], modal_values={"email": "not an email", "name": "A"})
    await first._handle_view(VerifyMenu(cog, []))
    assert "not a UNSW email" in first.text()

    second = FakeInteraction(first.client, first.user, first.guild, press=["UNSW email"])
    await second._handle_view(VerifyMenu(cog, []))
    assert "slow down" in second.text() and second.last.ephemeral
    assert not any(s.kind == "modal" for s in second.log)


async def test_cancel_button_works(cog, config):
    interaction = itx(press=[CANCEL_LABEL])
    interaction.client.fetch_channel = AsyncMock(return_value=object())
    await interaction._handle_view(VerifyMenu(cog, config.disabled_methods))

    database.verify.delete_non_otp_by_id.assert_awaited_once_with(interaction.guild_id, interaction.user.id)
    assert "cancelled" in interaction.text() and interaction.last.ephemeral


def with_pending(config: VerifyConfig, interaction: FakeInteraction) -> FakeMember:
    member = FakeMember(interaction.guild, "requester")
    config.non_otp = [VerifyNonOTPConfig(user_id=member.id, name="a", email="a@gmail.com"),
                      VerifyNonOTPConfig(user_id=12345, name="b", email="b@gmail.com")]  # left the server
    database.verify.delete_all_non_otp = AsyncMock()
    interaction.client.fetch_channel = AsyncMock(return_value=object())
    return member


async def test_turning_off_nonunsw_warns_then_deletes_pending_requests(cog, config):
    interaction = itx(press=["turn off"])
    member = with_pending(config, interaction)
    await invoke(cog.set_method, interaction, "nonunsw", False)

    assert "deletes all 2 pending" in interaction.log[0].embed.description
    database.verify.delete_all_non_otp.assert_awaited_once_with(interaction.guild_id)
    assert config.disabled_methods == ["nonunsw"]
    assert "deleted 2 pending" in interaction.text()
    assert len(member.dms) == 1


async def test_cancelling_the_warning_changes_nothing(cog, config):
    interaction = itx(press=["cancel"])
    member = with_pending(config, interaction)
    await invoke(cog.set_method, interaction, "nonunsw", False)

    database.verify.delete_all_non_otp.assert_not_awaited()
    assert config.disabled_methods == []
    assert "nothing changed" in interaction.text() and not member.dms


async def test_cancel_from_a_button_defers_with_thinking_so_replies_stay_private(cog, config):
    interaction = MagicMock(guild_id=1, response=MagicMock(defer=AsyncMock()), followup=MagicMock(send=AsyncMock()),
                            client=MagicMock(fetch_channel=AsyncMock(return_value=object())))
    await cog.nonunsw_cancel.callback(cog, interaction)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)


@pytest.mark.parametrize("form", [UNSWForm, NonUNSWForm])
async def test_forms_defer_with_thinking_so_replies_stay_private(form):
    modal = form()
    modal.email._value = "not an email"
    modal.name._value = "A"
    interaction = MagicMock(guild_id=1, response=MagicMock(defer=AsyncMock()), followup=MagicMock(send=AsyncMock()))
    await modal.on_submit(interaction)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)


async def test_manual_verifying_keeps_one_email_per_account(cog, config):
    config.verified_users = [VerifiedUser(user_id=9, name="A", email="taken@x.com")]
    database.verify.get_verified_user_by_email = AsyncMock(return_value=config.verified_users[0])
    database.verify.bulk_insert_verified_user = AsyncMock()

    interaction = itx()
    await invoke(cog.add_verified, interaction, FakeMember(interaction.guild), None, "Taken@x.com")
    assert "already has this email" in interaction.text() and interaction.last.ephemeral

    csv = b"user_id,name,email\n1,B,new@x.com\n2,C,NEW@x.com\n3,D,taken@x.com\n"
    attachment = SimpleNamespace(content_type="text/csv", read=AsyncMock(return_value=csv))
    interaction = itx()
    await invoke(cog.import_verified, interaction, attachment)
    added = database.verify.bulk_insert_verified_user.await_args.args[1]
    assert [u.user_id for u in added] == [1] and "2 rows" in interaction.text() and interaction.last.ephemeral


async def test_add_verified_updates_someone_already_verified(cog, config):
    me = VerifiedUser(user_id=5, name="Old", email="old@x.com")
    database.verify.get_verified_user_by_id = AsyncMock(return_value=me)
    database.verify.get_verified_user_by_email = AsyncMock(return_value=VerifiedUser(user_id=9, name="B", email="taken@x.com"))
    database.verify.update_verified_user = AsyncMock(return_value=True)
    interaction = itx()
    member = FakeMember(interaction.guild)
    member.id = 5

    await invoke(cog.add_verified, interaction, member, None, "Taken@x.com")
    assert "already has this email" in interaction.text()
    database.verify.update_verified_user.assert_not_awaited()

    await invoke(cog.add_verified, interaction, member, " New ", None)
    saved = database.verify.update_verified_user.await_args.args[1]
    assert (saved.user_id, saved.name, saved.email) == (5, "New", "old@x.com")

    await invoke(cog.add_verified, interaction, member, None, None)
    assert "already verified, give a new name or email" in interaction.text()
    assert database.verify.update_verified_user.await_count == 1


async def test_database_writes():
    db = VerifyDatabase.__new__(VerifyDatabase)
    db._col = MagicMock(update_one=AsyncMock())
    await db.set_method_enabled(1, "nonunsw", False)
    db._col.update_one.assert_awaited_with({"_id": 1}, {"$addToSet": {"disabled_methods": "nonunsw"}})
    await db.set_method_enabled(1, "nonunsw", True)
    db._col.update_one.assert_awaited_with({"_id": 1}, {"$pull": {"disabled_methods": "nonunsw"}})
    await db.set_menu(1, 2, 3)
    db._col.update_one.assert_awaited_with({"_id": 1}, {"$set": {"menu_channel_id": 2, "menu_message_id": 3}})


def test_old_documents_load_with_defaults():
    config = VerifyConfig(_id=1, approval_channel_id=2, verify_role_id=3)
    assert config.disabled_methods == [] and config.menu_message_id is None
