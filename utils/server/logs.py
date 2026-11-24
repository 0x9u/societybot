from datetime import datetime
from typing import Any, Literal, get_args

from discord import AuditLogAction as Action, Color, Permissions
from discord.utils import format_dt

from utils.embeds import BRAND_COLOR, ERROR_COLOR, SUCCESS_COLOR

Category = Literal["messages", "members", "roles", "channels", "moderation", "voice", "server"]
CATEGORIES: tuple[Category, ...] = get_args(Category)

# action to (category, title, colour)
AUDIT_EVENTS: dict[Action, tuple[str, str, Color]] = {
    Action.ban: ("moderation", "Member banned", ERROR_COLOR),
    Action.unban: ("moderation", "Member unbanned", SUCCESS_COLOR),
    Action.kick: ("moderation", "Member kicked", ERROR_COLOR),
    Action.member_prune: ("moderation", "Members pruned", ERROR_COLOR),
    Action.member_move: ("moderation", "Members moved between voice channels", BRAND_COLOR),
    Action.member_disconnect: ("moderation", "Member disconnected from voice", ERROR_COLOR),
    Action.bot_add: ("moderation", "Bot added", BRAND_COLOR),
    Action.member_update: ("members", "Member updated", BRAND_COLOR),
    Action.member_role_update: ("members", "Member roles changed", BRAND_COLOR),
    Action.role_create: ("roles", "Role created", SUCCESS_COLOR),
    Action.role_update: ("roles", "Role updated", BRAND_COLOR),
    Action.role_delete: ("roles", "Role deleted", ERROR_COLOR),
    Action.channel_create: ("channels", "Channel created", SUCCESS_COLOR),
    Action.channel_update: ("channels", "Channel updated", BRAND_COLOR),
    Action.channel_delete: ("channels", "Channel deleted", ERROR_COLOR),
    Action.overwrite_create: ("channels", "Channel permissions added", SUCCESS_COLOR),
    Action.overwrite_update: ("channels", "Channel permissions updated", BRAND_COLOR),
    Action.overwrite_delete: ("channels", "Channel permissions removed", ERROR_COLOR),
    Action.thread_create: ("channels", "Thread created", SUCCESS_COLOR),
    Action.thread_update: ("channels", "Thread updated", BRAND_COLOR),
    Action.thread_delete: ("channels", "Thread deleted", ERROR_COLOR),
    Action.guild_update: ("server", "Server updated", BRAND_COLOR),
    Action.emoji_create: ("server", "Emoji added", SUCCESS_COLOR),
    Action.emoji_update: ("server", "Emoji updated", BRAND_COLOR),
    Action.emoji_delete: ("server", "Emoji removed", ERROR_COLOR),
    Action.sticker_create: ("server", "Sticker added", SUCCESS_COLOR),
    Action.sticker_update: ("server", "Sticker updated", BRAND_COLOR),
    Action.sticker_delete: ("server", "Sticker removed", ERROR_COLOR),
    Action.webhook_create: ("server", "Webhook created", SUCCESS_COLOR),
    Action.webhook_update: ("server", "Webhook updated", BRAND_COLOR),
    Action.webhook_delete: ("server", "Webhook deleted", ERROR_COLOR),
    Action.invite_create: ("server", "Invite created", SUCCESS_COLOR),
    Action.invite_delete: ("server", "Invite deleted", ERROR_COLOR),
}


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def format_value(value: Any) -> str:
    if value is None:
        return "*none*"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, datetime):
        return format_dt(value, "f")
    if mention := getattr(value, "mention", None):
        return mention
    if name := getattr(value, "name", None):
        return str(name)
    return clip(str(value), 200)


def _mentions(roles: list) -> str:
    # deleted roles come through as bare objects w/ only an id
    return ", ".join(r.mention if hasattr(r, "mention") else f"`{r.id}`" for r in roles)


def describe_changes(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """One line per field an audit log entry changed."""
    lines: list[str] = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if key == "roles":  # discord sends these as the roles added and removed, not the full lists
            if new:
                lines.append(f"**Roles added:** {_mentions(new)}")
            if old:
                lines.append(f"**Roles removed:** {_mentions(old)}")
        elif key == "overwrites":
            lines.append("**Channel permission overrides changed**")
        elif isinstance(old, Permissions) or isinstance(new, Permissions):
            was, now = dict(old or Permissions.none()), dict(new or Permissions.none())
            if added := [p for p, on in now.items() if on and not was[p]]:
                lines.append(f"**Permissions added:** {', '.join(added)}")
            if removed := [p for p, on in was.items() if on and not now[p]]:
                lines.append(f"**Permissions removed:** {', '.join(removed)}")
        elif old != new:
            lines.append(f"**{key.replace('_', ' ').capitalize()}:** {format_value(old)} → {format_value(new)}")
    return lines


def describe_target(target: Any, before: dict[str, Any]) -> str:
    # something deleted only comes back as an id, its old name is in the entry
    if mention := getattr(target, "mention", None):
        return mention
    name = before.get("name") or getattr(target, "name", None) or getattr(target, "code", None)
    target_id = getattr(target, "id", None)
    if name and target_id:
        return f"{name} (`{target_id}`)"
    return str(name or target_id or "*unknown*")
