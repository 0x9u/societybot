from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from database import database, VerifyConfig, VerifyOTPConfig
from modals.verify.otp_form import confirm_otp
from tests.society.harness import FakeBot, FakeGuild, FakeInteraction, FakeMember, FakeRole
from utils.server.otp import create_otp, otp_key

EMAIL = "z1234567@unsw.edu.au"


@pytest.fixture
def setup(monkeypatch):
    guild = FakeGuild()
    role = FakeRole(guild, "verified")
    member = FakeMember(guild)
    pending: dict[int, VerifyOTPConfig] = {}

    async def delete_otp_by_id(_, user_id):
        return pending.pop(user_id, None) is not None

    monkeypatch.setattr(database, "verify", SimpleNamespace(
        get_settings=AsyncMock(return_value=VerifyConfig(_id=guild.id, approval_channel_id=1, verify_role_id=role.id)),
        get_otp_by_id=AsyncMock(side_effect=lambda _, user_id: pending.get(user_id)),
        delete_otp_by_id=delete_otp_by_id,
        get_verified_user_by_email=AsyncMock(return_value=None),
        get_verified_user_by_id=AsyncMock(return_value=None),
        insert_verified_user=AsyncMock(return_value=True),
    ), raising=False)

    def request_code() -> str:
        # what UNSWForm saves: no code, it's recomputed from user + email
        pending[member.id] = VerifyOTPConfig(user_id=member.id, name="Ash", email=EMAIL)
        return create_otp(otp_key(member.id, EMAIL))

    return SimpleNamespace(guild=guild, role=role, member=member, request_code=request_code,
                           itx=lambda: FakeInteraction(FakeBot(), member, guild))


async def test_wrong_code_burns_the_code_and_a_fresh_right_one_verifies(setup):
    code = setup.request_code()
    wrong = str((int(code) + 1) % 10**6).zfill(6)

    interaction = setup.itx()
    await confirm_otp(interaction, wrong)
    assert "wrong or expired" in interaction.text()

    # one try per code, even the right one is refused now
    interaction = setup.itx()
    await confirm_otp(interaction, code)
    assert "don't have a code waiting" in interaction.text()
    database.verify.insert_verified_user.assert_not_awaited()
    assert setup.role not in setup.member.roles

    interaction = setup.itx()
    await confirm_otp(interaction, setup.request_code())
    assert "You're verified." in interaction.text()
    saved = database.verify.insert_verified_user.await_args.args[1]
    assert (saved.user_id, saved.email) == (setup.member.id, EMAIL)
    assert setup.role in setup.member.roles


def test_old_pending_rows_with_a_stored_code_still_load():
    row = VerifyOTPConfig.model_validate({"user_id": 1, "name": "Ash", "email": EMAIL, "otp": "123456"})
    assert "otp" not in row.model_dump(by_alias=True)
