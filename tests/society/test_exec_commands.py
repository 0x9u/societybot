import pytest

from cogs.society.exec import Exec
from database import database
from tests.society.harness import FakeInteraction, invoke
from utils.permissions import PermissionError


async def test_set_channels_saves_config(soc):
    cog = Exec(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.set_channels, itx, exec_channel=soc.exec_channel, events_channel=soc.events_channel,
                 events_role=soc.member_role, reminders=False)
    assert "Channels saved" in itx.text()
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
    assert "Nothing waiting on an exec" in itx.text()


async def test_set_policy_then_policies_shows_it(soc):
    cog = Exec(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec, modal_values={
        "One rule per line (shown before the base rules)": "No glitter\n\n  Return the keys  "})
    await invoke(cog.set_policy, itx, kind="PRINTING")
    assert "Saved 2 rules" in itx.text()

    shown = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.policies, shown)
    assert "• No glitter" in shown.text() and "• Return the keys" in shown.text()

    audit = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.audit_log, audit)
    assert "policy" in audit.text() and "2 lines" in audit.text()

