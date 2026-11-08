import io
from collections import deque

from PIL import Image, ImageDraw, ImageFont

from config import config
from database.users import LEVEL_REWARD_COINS
from utils.economy.economy import JOBS
from utils.economy.farm import CROPS
from utils.economy.items import ITEMS
from utils.games.memegen import font

ACTIVE_WINDOW_SECONDS = 600
SPAM_SECONDS = 5  # messages closer together than this earn nothing
MESSAGES_PER_STEP = 5
MAX_MULTIPLIER = 5
MAX_REWARD_LINES = 5

WIDTH, HEIGHT = 900, 300
BACKGROUND_TOP, BACKGROUND_BOTTOM = (43, 45, 66), (24, 25, 38)
PANEL = (54, 57, 82)
ACCENT = (88, 101, 242)
GOLD = (254, 208, 92)
WHITE = (255, 255, 255)
MUTED = (181, 186, 214)


class ActivityTracker:
    # shortcut: kept in memory so a restart resets everyone's streak, store it if streaks should survive restarts
    def __init__(self):
        self.recent: dict[int, deque[float]] = {}

    def record(self, user_id: int, now: float) -> int | None:
        """The xp multiplier this message earns, more recent messages means a higher one. None if it's spam."""
        times = self.recent.setdefault(user_id, deque())
        if times and now - times[-1] < SPAM_SECONDS:
            return None
        while times and now - times[0] > ACTIVE_WINDOW_SECONDS:
            times.popleft()
        times.append(now)
        return min(MAX_MULTIPLIER, 1 + (len(times) - 1) // MESSAGES_PER_STEP)


def message_xp(multiplier: int) -> int:
    return config.message_xp_reward * multiplier


def level_rewards(levels: range) -> list[str]:
    coins = sum(LEVEL_REWARD_COINS * level for level in levels)
    return ([f"+{coins:,} coins"]
            + [f"Job: {name}" for name, job in JOBS.items() if job.level in levels]
            + [f"Crop: {crop.name}" for crop in CROPS.values() if crop.level in levels]
            + [f"Shop: {item.name}" for item in ITEMS if item.level_requirement in levels])


def _ellipsize(text: str, face: ImageFont.FreeTypeFont, width: int) -> str:
    if face.getlength(text) <= width:
        return text
    while text and face.getlength(text + "...") > width:
        text = text[:-1]
    return text + "..."


def _bar(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], fraction: float) -> None:
    x0, y0, x1, y1 = box
    radius = (y1 - y0) // 2
    draw.rounded_rectangle(box, radius, fill=BACKGROUND_BOTTOM)
    filled = x0 + round((x1 - x0) * max(0.0, min(fraction, 1.0)))
    if filled > x0 + 2 * radius:
        draw.rounded_rectangle((x0, y0, filled, y1), radius, fill=GOLD)


def _circle(picture: Image.Image, size: int) -> tuple[Image.Image, Image.Image]:
    # drawn large then shrunk, otherwise the edge of the circle comes out jagged
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4, size * 4), fill=255)
    return picture.convert("RGB").resize((size, size)), mask.resize((size, size), Image.Resampling.LANCZOS)


def render_level_card(avatar: bytes, level: int, rewards: list[str], xp: int, next_xp: int) -> io.BytesIO:
    card = Image.new("RGB", (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(card)
    for y in range(HEIGHT):
        t = y / HEIGHT
        draw.line((0, y, WIDTH, y), fill=tuple(round(a + (b - a) * t) for a, b in zip(BACKGROUND_TOP, BACKGROUND_BOTTOM, strict=True)))

    # left: avatar
    draw.ellipse((32, 42, 248, 258), fill=ACCENT)
    picture, mask = _circle(Image.open(io.BytesIO(avatar)), 200)
    card.paste(picture, (40, 50), mask)

    # middle: the new level, it shrinks so long numbers stay clear of the panel
    draw.text((280, 70), "NEW LVL", font=font(36), fill=MUTED)
    number, size = str(level), 120
    while font(size).getlength(number) > 250:
        size -= 8
    draw.text((276, 112), number, font=font(size), fill=GOLD)

    # right: rewards and the next level
    panel_x, text_x, text_width = 550, 574, 276
    draw.rounded_rectangle((panel_x, 24, WIDTH - 24, HEIGHT - 24), 20, fill=PANEL)
    draw.text((text_x, 40), "REWARDS", font=font(22), fill=GOLD)
    shown = rewards[:MAX_REWARD_LINES]
    if len(rewards) > MAX_REWARD_LINES:
        shown[-1] = f"+{len(rewards) - MAX_REWARD_LINES + 1} more"
    reward_font = font(20)
    for i, line in enumerate(shown):
        draw.text((text_x, 72 + i * 27), _ellipsize(line, reward_font, text_width), font=reward_font, fill=WHITE)

    draw.text((text_x, 212), "NEXT LEVEL", font=font(16), fill=MUTED)
    draw.text((text_x, 230), f"{xp:,} / {next_xp:,} XP", font=font(18), fill=WHITE)
    _bar(draw, (text_x, 255, text_x + text_width - 8, 265), xp / next_xp if next_xp else 0)

    image = io.BytesIO()
    card.save(image, "PNG")
    image.seek(0)
    return image
