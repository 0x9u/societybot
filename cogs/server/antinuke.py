from discord.ext import commands
from utils.categories import SERVER
from discord import (app_commands, Interaction, Embed, Color, Guild, Member, User, Role, TextChannel, Object,
                     AuditLogEntry, AuditLogAction, CategoryChannel, Forbidden, HTTPException, NotFound, Permissions)
from discord.abc import GuildChannel

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Literal

from database import database
from database.antinuke import AntiNukeConfig
from utils.embeds import error_embed, success_embed
from utils.server.antinuke import (DEFAULT_LIMITS, RateTracker, is_dangerous,
                            gained_dangerous, over_limit)

COUNTED = {
    AuditLogAction.channel_create: "channel_create",
    AuditLogAction.channel_delete: "channel_delete",
    AuditLogAction.role_create: "role_create",
    AuditLogAction.role_delete: "role_delete",
    AuditLogAction.ban: "ban",
    AuditLogAction.kick: "kick",
    AuditLogAction.webhook_create: "webhook_create",
    AuditLogAction.member_prune: "member_prune",
}
# deleted things are kept this long so a nuke can be undone
CACHE_SECONDS = 120
QUARANTINE_ROLE = "Quarantined"
NEEDED = Permissions(view_audit_log=True, manage_roles=True, manage_channels=True, ban_members=True,
                     kick_members=True, manage_webhooks=True)


async def owner_only(interaction: Interaction) -> bool:
    # admins can't be trusted to configure what protects the server from admins
    if interaction.guild is not None and (interaction.user.id == interaction.guild.owner_id
                                          or await interaction.client.is_owner(interaction.user)):  # type: ignore[attr-defined]
        return True
    raise app_commands.CheckFailure("Only the server owner can change anti-nuke.")


class AntiNuke(commands.GroupCog, name="antinuke", description="Protects the server from rogue admins and nukes", group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.tracker = RateTracker()
        # (guild, id) -> (when, channel or role) for things deleted recently
        self.deleted: dict[tuple[int, int], tuple[float, GuildChannel | Role]] = {}
        # (guild, user) -> when they were punished, later actions in the same burst are undone straight away
        self.punished: dict[tuple[int, int], float] = {}

    async def cog_app_command_error(self, interaction: Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure) and not interaction.response.is_done():
            await interaction.response.send_message(embed=error_embed(str(error)), ephemeral=True)

    def remember(self, guild_id: int, obj: GuildChannel | Role):
        now = time.time()
        self.deleted[(guild_id, obj.id)] = (now, obj)
        for key in [k for k, (t, _) in self.deleted.items() if now - t > CACHE_SECONDS]:
            del self.deleted[key]

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: GuildChannel):
        self.remember(channel.guild.id, channel)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: Role):
        self.remember(role.guild.id, role)

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: AuditLogEntry):
        guild, executor_id = entry.guild, entry.user_id
        if executor_id is None:
            return
        config = await database.antinuke.get_by_id(guild.id)
        if config is None or not config.enabled:
            return
        trusted = executor_id in (guild.owner_id, self.bot.user.id) or executor_id in config.whitelist  # type: ignore[union-attr]
        target_id = getattr(entry.target, "id", 0) or 0

        if entry.action == AuditLogAction.bot_add:
            if not trusted and config.block_bots and (bot := guild.get_member(target_id)):
                await self.ok(bot.kick(reason=f"Anti-nuke: bot added by untrusted user {executor_id}"))
                await self.log(guild, config, ":robot: Bot removed",
                               f"<@{executor_id}> added {bot.mention}, only trusted users can add bots.")
            return
        if trusted:
            return

        now = time.time()
        key = (guild.id, executor_id)
        recently_punished = now - self.punished.get(key, 0) < CACHE_SECONDS

        if name := COUNTED.get(entry.action):
            if recently_punished:
                # still going after being punished, undo as it happens
                await self.undo(guild, name, target_id)
                return
            count = self.tracker.hit(guild.id, executor_id, name, target_id, now, config.window)
            if over_limit(name, count, config.limits):
                await self.punish(guild, config, executor_id, f"{count}× {name.replace('_', ' ')} in {config.window}s")
            return

        reason = None
        if entry.action == AuditLogAction.role_update:
            before = getattr(entry.before, "permissions", None)
            after = getattr(entry.after, "permissions", None)
            if before is not None and after is not None and gained_dangerous(before, after):
                # set before awaiting, so the next event of a burst doesn't punish them a second time
                self.punished[key] = now
                if role := guild.get_role(target_id):
                    await self.ok(role.edit(permissions=before, reason="Anti-nuke: dangerous permissions reverted"))
                reason = f"gave <@&{target_id}> dangerous permissions"
        elif entry.action == AuditLogAction.member_role_update:
            added = [guild.get_role(r.id) for r in getattr(entry.after, "roles", [])]
            dangerous = [r for r in added if r is not None and is_dangerous(r.permissions)]
            if dangerous and (member := guild.get_member(target_id)):
                self.punished[key] = now
                await self.ok(member.remove_roles(*dangerous, reason="Anti-nuke: dangerous role given by untrusted user"))
                reason = f"gave {member.mention} dangerous roles ({', '.join(r.name for r in dangerous)})"
        elif entry.action == AuditLogAction.guild_update:
            if getattr(entry.before, "vanity_url_code", None) != getattr(entry.after, "vanity_url_code", None):
                reason = "changed the vanity URL"
        if reason and recently_punished:
            await self.log(guild, config, ":rotating_light: Still going after being punished", f"<@{executor_id}> {reason}.")
        elif reason:
            await self.punish(guild, config, executor_id, reason)

    @commands.Cog.listener()
    async def on_member_join(self, member: Member):
        config = await database.antinuke.get_by_id(member.guild.id)
        if config is None or not config.enabled or member.bot or not config.min_account_age_days or member.id in config.whitelist:
            return
        age = datetime.now(timezone.utc) - member.created_at
        if age < timedelta(days=config.min_account_age_days):
            await self.ok(member.send(embed=error_embed(
                f"Your account is too new to join **{member.guild.name}** "
                f"(it needs to be {config.min_account_age_days}+ days old).")))
            await self.ok(member.kick(reason="Anti-nuke join gate: account too new"))
            await self.log(member.guild, config, ":door: Join gate", f"Kicked {member.mention}, account is {age.days} days old.")

    @staticmethod
    async def attempt(coro):
        # the result (a new channel, role...), or None if discord refused
        try:
            return await coro
        except (Forbidden, HTTPException, NotFound) as e:
            logging.warning(f"Anti-nuke action failed: {e}")
            return None

    @staticmethod
    async def ok(coro) -> bool:
        try:
            await coro
            return True
        except (Forbidden, HTTPException, NotFound) as e:
            logging.warning(f"Anti-nuke action failed: {e}")
            return False

    async def punish(self, guild: Guild, config: AntiNukeConfig, user_id: int, reason: str):
        now = time.time()
        self.punished[(guild.id, user_id)] = now
        for key in [k for k, t in self.punished.items() if now - t > CACHE_SECONDS]:
            del self.punished[key]
        member = guild.get_member(user_id)
        result = "not in the server anymore"
        if member is not None:
            if member.top_role >= guild.me.top_role:
                result = ":warning: **couldn't be punished**, their role is above mine. Move my role higher!"
            elif member.bot or config.punishment == "kick":
                result = "kicked" if await self.ok(member.kick(reason=f"Anti-nuke: {reason}")) else ":warning: **not kicked**, I was refused"
            elif config.punishment == "ban":
                ban = member.ban(reason=f"Anti-nuke: {reason}", delete_message_seconds=0)
                result = "banned" if await self.ok(ban) else ":warning: **not banned**, I was refused"
            else:
                result = await self.quarantine(guild, config, member, reason)

        undone = 0
        actions = self.tracker.take_recent(guild.id, user_id)
        # categories first so the channels inside can go back into them
        actions.sort(key=lambda a: not isinstance(self.deleted.get((guild.id, a[1]), (0, None))[1], CategoryChannel))
        for action, target_id in actions:
            undone += await self.undo(guild, action, target_id)

        text = f"<@{user_id}> {reason}.\nThey were **{result}**." + (f"\nUndid {undone} of their actions." if undone else "")
        await self.log(guild, config, ":rotating_light: Nuke attempt stopped", text)
        if guild.owner is not None:
            await self.ok(guild.owner.send(embed=Embed(title=f":rotating_light: Anti-nuke in {guild.name}", description=text,
                                                          color=Color.red())))

    async def quarantine(self, guild: Guild, config: AntiNukeConfig, member: Member, reason: str) -> str:
        role = guild.get_role(config.quarantine_role_id or 0)
        if role is None:
            role = await self.attempt(guild.create_role(name=QUARANTINE_ROLE, permissions=Permissions.none(),
                                                       reason="Anti-nuke quarantine role"))
            if role is not None:
                await database.antinuke.set_fields(guild.id, {"quarantine_role_id": role.id})
        removable = [r for r in member.roles if not r.is_default() and not r.managed and r < guild.me.top_role
                     and r != role]
        # save them first, so a crash mid strip can still be released
        # merged, punished again they have nothing left to strip and release needs the original list
        saved = {*config.quarantined.get(str(member.id), []), *(r.id for r in removable)}
        await database.antinuke.set_fields(guild.id, {f"quarantined.{member.id}": list(saved)})
        stripped = await self.ok(member.remove_roles(*removable, reason=f"Anti-nuke: {reason}"))
        if role is not None:
            await self.ok(member.add_roles(role, reason=f"Anti-nuke: {reason}"))
        return "quarantined" if stripped else ":warning: **not quarantined**, I was refused"

    async def undo(self, guild: Guild, action: str, target_id: int) -> int:
        cached = self.deleted.pop((guild.id, target_id), (0, None))[1]
        if action == "channel_delete" and isinstance(cached, GuildChannel):
            if cached.category_id and not guild.get_channel(cached.category_id):
                # clone sends the old parent id, a restored category sits in self.deleted under its old id
                parent = self.deleted.get((guild.id, cached.category_id), (0, None))[1]
                cached.category_id = parent.id if parent is not None and guild.get_channel(parent.id) else None
            channel = await self.attempt(cached.clone(reason="Anti-nuke: restoring deleted channel"))
            if channel is not None:
                await self.ok(channel.edit(position=cached.position))
                if isinstance(cached, CategoryChannel):
                    self.deleted[(guild.id, target_id)] = (time.time(), channel)
            return int(channel is not None)
        if action == "role_delete" and isinstance(cached, Role):
            role = await self.attempt(guild.create_role(
                # discord refuses to grant permissions the bot doesn't have itself
                name=cached.name, permissions=Permissions(cached.permissions.value & guild.me.guild_permissions.value), colour=cached.colour, hoist=cached.hoist,
                mentionable=cached.mentionable, reason="Anti-nuke: restoring deleted role"))
            if role is not None:
                await self.ok(role.edit(position=max(1, min(cached.position, guild.me.top_role.position - 1))))
            return int(role is not None)
        if action == "channel_create" and (channel := guild.get_channel(target_id)):
            return int(await self.ok(channel.delete(reason="Anti-nuke: removing nuke channel")))
        if action == "role_create" and (role := guild.get_role(target_id)):
            return int(await self.ok(role.delete(reason="Anti-nuke: removing nuke role")))
        if action == "ban":
            return int(await self.ok(guild.unban(Object(target_id), reason="Anti-nuke: undoing nuke ban")))
        if action == "webhook_create" and (webhook := await self.attempt(self.bot.fetch_webhook(target_id))):
            return int(await self.ok(webhook.delete(reason="Anti-nuke: removing nuke webhook")))
        return 0

    async def log(self, guild: Guild, config: AntiNukeConfig, title: str, text: str):
        channel = guild.get_channel(config.log_channel_id or 0)
        if isinstance(channel, TextChannel):
            await self.ok(channel.send(embed=Embed(title=title, description=text, color=Color.red(),
                                                       timestamp=datetime.now(timezone.utc))))

    @app_commands.command(name="setup", description="Turn anti-nuke on or off and choose how to punish (server owner only).")
    @app_commands.describe(log_channel="Where to report what anti-nuke does",
                           punishment="quarantine strips all roles (undo with release), or kick/ban")
    @app_commands.guild_only()
    @app_commands.check(owner_only)
    async def setup_(self, interaction: Interaction, enabled: bool, log_channel: TextChannel | None = None,
                     punishment: Literal["quarantine", "kick", "ban"] | None = None):
        assert interaction.guild is not None
        fields: dict = {"enabled": enabled}  # options left out keep their current value
        if log_channel is not None:
            fields["log_channel_id"] = log_channel.id
        if punishment is not None:
            fields["punishment"] = punishment
        await database.antinuke.set_fields(interaction.guild.id, fields)
        punishment = (await database.antinuke.get_or_default(interaction.guild.id)).punishment
        missing = [p for p, needed in NEEDED if needed and not getattr(interaction.guild.me.guild_permissions, p)]
        warning = (f"\n:warning: I'm missing: {', '.join(missing)}." if missing else "") + \
                  "\nKeep my role near the top, I can only stop people below it."
        await interaction.response.send_message(embed=success_embed(
            f"Anti-nuke is **{'on' if enabled else 'off'}**, punishment: **{punishment}**.{warning}"), ephemeral=True)

    @app_commands.command(name="whitelist", description="Trust or untrust someone, trusted users are never punished (server owner only).")
    @app_commands.guild_only()
    @app_commands.check(owner_only)
    async def whitelist(self, interaction: Interaction, user: User, trust: bool = True):
        assert interaction.guild is not None
        await database.antinuke.toggle_whitelist(interaction.guild.id, user.id, trust)
        await interaction.response.send_message(embed=success_embed(
            f"{user.mention} is {'now trusted' if trust else 'no longer trusted'}."), ephemeral=True)

    @app_commands.command(name="limit", description="How many of an action someone can do per window (server owner only).")
    @app_commands.choices(action=[app_commands.Choice(name=a.replace("_", " "), value=a) for a in DEFAULT_LIMITS])
    @app_commands.describe(count="Allowed per window, more than this is punished", window="Seconds (applies to all actions)")
    @app_commands.guild_only()
    @app_commands.check(owner_only)
    async def limit(self, interaction: Interaction, action: str, count: app_commands.Range[int, 0, 50],
                    window: app_commands.Range[int, 5, 3600] | None = None):
        assert interaction.guild is not None
        fields: dict = {f"limits.{action}": count}
        if window is not None:
            fields["window"] = window
        await database.antinuke.set_fields(interaction.guild.id, fields)
        await interaction.response.send_message(embed=success_embed(
            f"{action.replace('_', ' ')}: {count} allowed" + (f", window {window}s" if window else "")), ephemeral=True)

    @app_commands.command(name="join_gate", description="Kick new accounts and bots added by untrusted users (server owner only).")
    @app_commands.describe(min_account_age_days="Kick accounts younger than this (0 = off)",
                           block_bots="Kick bots added by anyone who isn't trusted")
    @app_commands.guild_only()
    @app_commands.check(owner_only)
    async def join_gate(self, interaction: Interaction, min_account_age_days: app_commands.Range[int, 0, 365],
                        block_bots: bool = True):
        assert interaction.guild is not None
        await database.antinuke.set_fields(interaction.guild.id, {
            "min_account_age_days": min_account_age_days, "block_bots": block_bots})
        await interaction.response.send_message(embed=success_embed(
            f"New accounts: {f'must be {min_account_age_days}+ days old' if min_account_age_days else 'allowed'}. "
            f"Bots from untrusted users: {'kicked' if block_bots else 'allowed'}."), ephemeral=True)

    @app_commands.command(name="release", description="Give a quarantined member their roles back (server owner only).")
    @app_commands.guild_only()
    @app_commands.check(owner_only)
    async def release(self, interaction: Interaction, member: Member):
        assert interaction.guild is not None
        config = await database.antinuke.get_or_default(interaction.guild.id)
        saved = config.quarantined.get(str(member.id))
        if saved is None:
            await interaction.response.send_message(embed=error_embed("They aren't quarantined."), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        roles = [r for r in map(interaction.guild.get_role, saved) if r is not None]
        if not await self.ok(member.add_roles(*roles, reason=f"Anti-nuke release by {interaction.user}")):
            await interaction.followup.send(embed=error_embed("I couldn't give their roles back, check my role is above them."))
            return
        if quarantine := interaction.guild.get_role(config.quarantine_role_id or 0):
            await self.ok(member.remove_roles(quarantine, reason="Anti-nuke release"))
        await database.antinuke.unset(interaction.guild.id, f"quarantined.{member.id}")
        self.punished.pop((interaction.guild.id, member.id), None)
        await interaction.followup.send(embed=success_embed(f"Released {member.mention}, gave back {len(roles)} roles."))

    @app_commands.command(name="lockdown", description="Stop everyone sending messages in every channel, or undo it (server owner only).")
    @app_commands.guild_only()
    @app_commands.check(owner_only)
    async def lockdown(self, interaction: Interaction, on: bool):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        config = await database.antinuke.get_or_default(guild.id)
        everyone = guild.default_role
        changed = []
        if on:
            for channel in guild.channels:
                if isinstance(channel, CategoryChannel):
                    continue
                overwrite = channel.overwrites_for(everyone)
                if overwrite.send_messages is not False:
                    overwrite.send_messages = False
                    overwrite.send_messages_in_threads = False
                    if await self.ok(channel.set_permissions(everyone, overwrite=overwrite, reason="Lockdown")):
                        changed.append(channel.id)
            await database.antinuke.set_fields(guild.id, {"locked_channels": config.locked_channels + changed})
        else:
            for channel_id in config.locked_channels:
                if (channel := guild.get_channel(channel_id)) is not None:
                    overwrite = channel.overwrites_for(everyone)
                    overwrite.send_messages = None
                    overwrite.send_messages_in_threads = None
                    if await self.ok(channel.set_permissions(everyone, overwrite=overwrite, reason="Lockdown lifted")):
                        changed.append(channel_id)
            await database.antinuke.set_fields(guild.id, {"locked_channels": []})
        await interaction.followup.send(embed=success_embed(
            f":lock: Locked {len(changed)} channels." if on else f":unlock: Unlocked {len(changed)} channels."))

    @app_commands.command(name="status", description="Show anti-nuke settings (server owner only).")
    @app_commands.guild_only()
    @app_commands.check(owner_only)
    async def status(self, interaction: Interaction):
        assert interaction.guild is not None
        config = await database.antinuke.get_or_default(interaction.guild.id)
        limits = {**DEFAULT_LIMITS, **config.limits}
        embed = Embed(title=":shield: Anti-nuke", color=Color.green() if config.enabled else Color.dark_grey(),
                      description=f"**{'On' if config.enabled else 'Off'}** · punishment: {config.punishment}"
                                  f" · log: {f'<#{config.log_channel_id}>' if config.log_channel_id else 'none'}")
        embed.add_field(name=f"Limits per {config.window}s", inline=False,
                        value="\n".join(f"{a.replace('_', ' ')}: {n}" for a, n in limits.items()))
        embed.add_field(name="Always punished", inline=False,
                        value="giving a role dangerous permissions, giving someone a dangerous role, changing the vanity URL")
        embed.add_field(name="Trusted", value=", ".join(f"<@{u}>" for u in config.whitelist) or "only the owner")
        embed.add_field(name="Join gate", value=(f"accounts {config.min_account_age_days}+ days old"
                                                 if config.min_account_age_days else "off")
                                                + (", untrusted bots kicked" if config.block_bots else ""))
        if config.quarantined:
            embed.add_field(name="Quarantined", value=", ".join(f"<@{u}>" for u in config.quarantined), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AntiNuke(bot))
