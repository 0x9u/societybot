import pytest

from cogs.society.exec import Exec
from database import database, ExecDetails
from tests.society.harness import invoke_modal, FakeGuild, FakeInteraction, FakeMember, invoke
from utils.permissions import PermissionError


async def test_set_channels_saves_config(soc):
    cog = Exec(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.set_channels, itx, exec_channel=soc.exec_channel, events_channel=soc.events_channel,
                 events_role=soc.member_role, reminders=False)
    assert "channels saved" in itx.text()
    config = await database.portal.get_or_default(soc.guild.id)
    assert (config.exec_channel_id, config.events_channel_id, config.events_role_id, config.reminders) == (
        soc.exec_channel.id, soc.events_channel.id, soc.member_role.id, False)


async def test_exec_commands_need_exec_permission(soc):
    cog = Exec(soc.bot)
    with pytest.raises(PermissionError):
        await invoke(cog.queue, FakeInteraction(soc.bot, soc.member))
    # admins get through without a role
    itx = FakeInteraction(soc.bot, soc.admin)
    await invoke(cog.queue, itx)
    assert "nothing waiting on an exec" in itx.text()


async def test_set_policy_then_policies_shows_it(soc):
    cog = Exec(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec, modal_values={
        "one rule per line, goes before base rules": "No glitter\n\n  Return the keys  "})
    await invoke(cog.set_policy, itx, kind="PRINTING")
    assert "saved 2 rules" in itx.text()

    shown = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.policies, shown)
    assert "• No glitter" in shown.text() and "• Return the keys" in shown.text()

    audit = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.audit_log, audit)
    assert "policy" in audit.text() and "2 lines" in audit.text()



DETAILS = {"full_name", "zid", "phone", "position"}


async def test_set_and_clear_exec_details(soc):
    cog = Exec(soc.bot)
    bad = FakeInteraction(soc.bot, soc.exec)
    await invoke_modal(cog.set_details, bad, DETAILS, full_name="Ash", zid="12345", phone="0400000000", position="President")
    assert "7 digits" in bad.text() and await database.exec_details.get_by_id(soc.exec.id) is None

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke_modal(cog.set_details, itx, DETAILS, full_name=" Ash Ketchum ", zid="Z1234567", phone="0400 000 000", position=" President ")
    assert "z1234567@ad.unsw.edu.au" in itx.text()
    saved = await database.exec_details.get_by_id(soc.exec.id)
    assert saved is not None and (saved.full_name, saved.zid, saved.phone, saved.position_in(soc.guild.id)) == (
        "Ash Ketchum", "z1234567", "0400 000 000", "President")
    raw = await database.exec_details._col.find_one({"_id": soc.exec.id})
    assert raw is not None and "Ash" not in str(raw) and "President" not in str(raw)  # encrypted at rest

    await invoke(cog.clear_details, FakeInteraction(soc.bot, soc.exec))
    assert await database.exec_details.get_by_id(soc.exec.id) is None


async def test_position_is_per_server_but_the_rest_is_shared(soc):
    cog = Exec(soc.bot)
    other = soc.bot.add_guild(FakeGuild())
    same_person = FakeMember(other, "Exec Ash", id=soc.exec.id, admin=True)
    await invoke_modal(cog.set_details, FakeInteraction(soc.bot, soc.exec), DETAILS,
                       full_name="Ash", zid="z1234567", phone="0400000000", position="President")
    await invoke_modal(cog.set_details, FakeInteraction(soc.bot, same_person), DETAILS,
                       full_name="Ash Ketchum", zid="z1234567", phone="0400000000", position="Treasurer")

    saved = await database.exec_details.get_by_id(soc.exec.id)
    assert saved is not None and saved.full_name == "Ash Ketchum"
    assert (saved.position_in(soc.guild.id), saved.position_in(other.id)) == ("President", "Treasurer")
    assert saved.position_in(1) is None


async def test_old_single_position_is_used_until_the_next_save(soc):
    other = soc.bot.add_guild(FakeGuild())
    await database.exec_details.insert(ExecDetails(_id=soc.exec.id, full_name="Ash", zid="z1234567", phone="0400000000", position="President"))
    saved = await database.exec_details.get_by_id(soc.exec.id)
    assert saved is not None and saved.position_in(other.id) == "President"

    await invoke_modal(Exec(soc.bot).set_details, FakeInteraction(soc.bot, soc.exec), DETAILS,
                       full_name="Ash", zid="z1234567", phone="0400000000", position="Treasurer")
    saved = await database.exec_details.get_by_id(soc.exec.id)
    assert saved is not None and saved.position_in(soc.guild.id) == "Treasurer" and saved.position_in(other.id) is None


async def test_set_details_is_exec_only(soc):
    with pytest.raises(PermissionError):
        await invoke(Exec(soc.bot).set_details, FakeInteraction(soc.bot, soc.member))
