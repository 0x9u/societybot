import io

from PIL import Image

from database.users import LEVEL_REWARD_COINS, User
from utils.economy.levels import (MAX_MULTIPLIER, MESSAGES_PER_STEP, SPAM_SECONDS, ActivityTracker, level_rewards,
                                  render_level_card)


def test_chatting_more_earns_a_bigger_multiplier():
    tracker = ActivityTracker()
    now = 0.0
    multipliers = []
    for _ in range(MESSAGES_PER_STEP * MAX_MULTIPLIER + 3):
        multipliers.append(tracker.record(1, now))
        now += SPAM_SECONDS
    assert multipliers[0] == 1 and multipliers[MESSAGES_PER_STEP] == 2 and multipliers[-1] == MAX_MULTIPLIER


def test_spam_earns_nothing_and_going_quiet_resets():
    tracker = ActivityTracker()
    assert tracker.record(1, 0.0) == 1
    assert tracker.record(1, SPAM_SECONDS - 1) is None
    for i in range(1, 10):
        tracker.record(1, i * SPAM_SECONDS)
    assert tracker.record(1, 100_000.0) == 1


def test_add_xp_can_gain_several_levels_and_pays_each():
    user = User(_id=1, xp_to_next_level=10)
    assert user.add_xp(35) == 2  # 10 then 20, with 5 left over
    assert (user.level, user.current_xp, user.xp_to_next_level) == (2, 5, 40)
    assert user.wallet == LEVEL_REWARD_COINS * (1 + 2)


def test_level_rewards_lists_coins_first():
    assert level_rewards(range(3, 4))[0] == f"+{LEVEL_REWARD_COINS * 3:,} coins"


def test_level_card_is_a_png():
    avatar = io.BytesIO()
    Image.new("RGB", (64, 64), (255, 0, 0)).save(avatar, "PNG")
    many = [f"Reward with quite a long name that will not fit {i}" for i in range(9)]
    card = Image.open(render_level_card(avatar.getvalue(), 123456, many, 5, 40))
    assert card.format == "PNG" and card.size == (900, 300)
