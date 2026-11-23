import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from discord import Color, Embed, Message
from discord.utils import snowflake_time
from config import config

TZ = ZoneInfo("Australia/Sydney")
DEFAULT_TIME = config.limits.qotd_default_time
IMAGE_LINK = re.compile(r"(https?://\S+\.(?:png|jpe?g|gif|webp)(?:\?\S*)?)", re.IGNORECASE)
IMAGE_FILES = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def parse_time(value: str) -> tuple[int, int] | None:
    # "21:00" (24 hour, society time) to (21, 0), None if its not a time
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", value.strip())
    return (int(match.group(1)), int(match.group(2))) if match else None

def sent_on(message_id: int) -> date:
    # discord ids have their creation time so no api call needed to date a message
    return snowflake_time(message_id).astimezone(TZ).date()

def beats(candidate: dict | None, count: int, today: date) -> bool:
    # new top message for today if no candidate yet, yesterday's candidate, or more reactions
    if candidate is None or candidate["day"] != today.isoformat():
        return count > 0
    return count > candidate["reaction_count"]

def top_reaction_count(message: Message) -> int:
    return max((r.count for r in message.reactions), default=0)

def quote_embed(message: Message) -> Embed:
    embed = Embed(title="quote of the day", color=Color.blue(),
                  description=f"{message.content}\n[jump to message]({message.jump_url})"[:4096])
    for reaction in sorted(message.reactions, key=lambda r: r.count, reverse=True)[:25]:
        embed.add_field(name=str(reaction.emoji), value=str(reaction.count))
    embed.set_author(name=message.author.display_name, icon_url=message.author.display_avatar.url)
    image = next((a.url for a in message.attachments if a.filename.lower().endswith(IMAGE_FILES) and not a.is_spoiler()), None) \
        or next(iter(IMAGE_LINK.findall(message.content)), None)
    if image:
        embed.set_image(url=image)
    embed.timestamp = message.created_at
    return embed

def now() -> datetime:
    return datetime.now(TZ)
