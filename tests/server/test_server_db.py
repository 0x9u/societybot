from database import QotdConfig, VerifiedUser, VerifyConfig
from tests.society.conftest import db  # noqa: F401  real mongo, skipped without TEST_MONGO_URI


async def test_qotd_candidate_only_moves_up(db):  # noqa: F811
    await db.qotd.insert(QotdConfig(_id=1, channel_id=2))
    pick = lambda count, day="2026-11-14": {"channel_id": 3, "message_id": count, "reaction_count": count, "day": day}

    await db.qotd.set_candidate(1, pick(5))
    await db.qotd.set_candidate(1, pick(3))  # a slower handler with a lower count loses
    assert (await db.qotd.get_by_id(1)).candidate["reaction_count"] == 5
    await db.qotd.set_candidate(1, pick(1, "2026-11-15"))  # a new day starts over
    assert (await db.qotd.get_by_id(1)).candidate == pick(1, "2026-11-15")


async def test_verified_user_is_only_pushed_once(db):  # noqa: F811
    await db.verify.insert(VerifyConfig(_id=1, approval_channel_id=2, verify_role_id=3))
    user = VerifiedUser(user_id=4, name="Ash", email="z1234567@unsw.edu.au")
    assert await db.verify.insert_verified_user(1, user)
    assert not await db.verify.insert_verified_user(1, user)
    assert len((await db.verify.get_by_id(1)).verified_users) == 1
