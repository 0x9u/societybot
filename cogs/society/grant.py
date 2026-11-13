from functools import partial

from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands
from config import config
from database import Permission
from database import SocietyConfig
from database import database
from database.society import GrantSubmission, receipt_still_useful
from discord import Color
from discord import Embed
from discord import Interaction
from modals.society import asset_form, parse_amount
from utils.embeds import error_embed
from utils.embeds import success_embed
from utils.permissions import has_permission
from utils.society.google import GoogleHttpError
from utils.society.google import download_file_from_drive
from utils.society.grant_submissions import GRANT_LABELS
from utils.society.grant_submissions import RUBRIC_ERRORS
from utils.society.grant_submissions import refresh_grants
from utils.society.grant_submissions import withdraw_grant as withdraw_submission
from utils.society.grants import ASSET_AIMS_CATEGORIES
from utils.society.grants import ASSET_CATEGORIES
from utils.society.grants import ASSET_GRANT_FORM_ID
from utils.society.grants import AssetEvidence
from utils.society.grants import asset_grant_answers
from utils.society.portal import grant_summary
from utils.society.portal import now
from utils.society.rubric import RubricAPIError, RubricMaybeSaved
from utils.society.rubric import fetch_settlements
from utils.society.rubric import submit_form
from utils.society.rubric import upload_file
from utils.society.society import EventIdInput, event_id_autocomplete
from views import Page
from views import PageGenerator
from views import PaginationView
import asyncio
from utils.society.portal import require_rubric


class Grant(commands.GroupCog, name="grant", description="Arc activity and asset grants", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="asset",
                          description="Apply for Arc's asset grant for a purchase (once per purchase).")
    @app_commands.describe(transaction_id="The expense for the asset, its receipt goes to Arc")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def asset_grant(self, interaction: Interaction, transaction_id: str):
        assert interaction.guild is not None
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        transaction = society.transactions.get(transaction_id)
        rubric = await database.rubrics.get_by_id(gid)
        contact = await database.exec_details.get_by_id(interaction.user.id)
        # before the form, nobody should fill it in for a purchase that cant apply
        problem = ("Transaction not found." if transaction is None
                   else "Only expenses can get an asset grant." if transaction.type != "DR"
                   else "Arc only takes asset grants within 30 days of the purchase." if not receipt_still_useful(transaction.date)
                   else "This expense has no receipt, Arc needs one." if transaction.receipt_id is None
                   else "Already applied, Arc gets one asset grant per purchase." if transaction_id in society.asset_grants
                   else "Please setup rubric first." if rubric is None
                   else "Save your contact details first (`/exec set_details`), Arc needs them." if contact is None
                   else None)
        if problem:
            await interaction.response.send_message(embed=error_embed(problem), ephemeral=True)
            return
        assert transaction is not None and transaction.receipt_id is not None and rubric and contact

        form = asset_form(ASSET_CATEGORIES)
        await form.send(interaction, retry=partial(self.asset_grant.callback, self, transaction_id=transaction_id))
        await form.wait()
        if form.submit_interaction is None:
            return
        interaction = form.submit_interaction
        category, description, photo = form["category"], form["description"], form.attachment("photo")
        long_term_aims, joint_with, notes = form.optional("long_term_aims"), form.optional("joint_with"), form.optional("notes")
        printed = form["printed"] == "Yes"
        try:
            quantity = int(form["quantity"].replace(",", ""))
        except ValueError:
            quantity = 0
        sale_text = form.optional("sale_price")
        sale_price = parse_amount(sale_text) if sale_text else None
        problem = ("The quantity must be a whole number above 0." if quantity < 1
                   else "The sale price has to be a dollar amount." if sale_text and sale_price is None
                   else f"Add the long-term aims, Arc asks for it on {category}." if category in ASSET_AIMS_CATEGORIES
                   and not long_term_aims
                   else "The photo has to be an image, attach it again." if not (photo.content_type or "").startswith("image/")
                   else None)
        if problem:
            await form.fail(problem)
            return
        if not await database.society.claim_grant(gid, "asset_grants", transaction_id, interaction.user.id):
            await interaction.followup.send(embed=error_embed("Already applied, Arc gets one asset grant per purchase."), ephemeral=True)
            return

        try:
            receipt, receipt_name = await download_file_from_drive(transaction.receipt_id)
            photo_url, receipt_url = await asyncio.gather(upload_file(await photo.read(), photo.filename),
                                                          upload_file(receipt.getvalue(), receipt_name))
            uuid = await submit_form(rubric.session_id, rubric.society_id, ASSET_GRANT_FORM_ID, asset_grant_answers(
                AssetEvidence(description=description, category=category, contact_name=contact.full_name,
                              contact_email=contact.email, quantity=quantity, total=abs(transaction.amount),
                              gst=abs(transaction.gst_amount), photo=(photo.filename, photo_url),
                              receipt=(transaction.description, receipt_url), joint_with=joint_with,
                              long_term_aims=long_term_aims,
                              sale_price=sale_price,
                              printed=printed, foreign_amount=transaction.foreign_amount, notes=notes)))
        except RubricMaybeSaved as e:  # NOTE: keep the claim, clearing it would let it go to arc twice
            # submitted_at marks it as lost so withdraw can free it
            await database.society.set_grant(gid, "asset_grants", transaction_id, GrantSubmission(
                submitted_at=now(), submitted_by=interaction.user.id))
            await interaction.followup.send(embed=error_embed(
                f"{e} If it isnt there, run `/grant withdraw_asset` then try again."), ephemeral=True)
            return
        except Exception as e:
            await database.society.set_grant(gid, "asset_grants", transaction_id, None)  # or it stays "submitting" forever
            if not isinstance(e, (*RUBRIC_ERRORS, GoogleHttpError)):
                raise
            await form.fail(f"Not submitted: {e}. You'll need to attach the photo again.")
            return
        await database.society.set_grant(gid, "asset_grants", transaction_id, GrantSubmission(
            uuid=uuid, status="submitted", submitted_at=now(), submitted_by=interaction.user.id))
        await interaction.followup.send(embed=success_embed(
            f"Asset grant submitted to Arc (`{uuid}`). Check on it with `/grant list_asset`."), ephemeral=True)

    @app_commands.command(name="list_asset", description="Asset grants submitted to Arc and where they're at.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def list_asset_grants(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        grants = await refresh_grants(gid, "asset_grants", society.asset_grants, await database.rubrics.get_by_id(gid))

        async def pages() -> PageGenerator:
            for tid, grant in grants.items():
                t = society.transactions.get(tid)
                yield Page(name=f"{t.description[:80] if t else 'Deleted purchase'} `{tid}`",
                           value=f"{GRANT_LABELS[grant.status]}" + (f", ${abs(t.amount):.2f}" if t else "")
                                 + (f"\nGrant `{grant.uuid}`" if grant.uuid else ""))
        view = await PaginationView.create(interaction, pages(), title="Asset grants", ephemeral=True,
                                           no_results_msg="No asset grants yet, apply with `/grant asset`.")
        await view.wait()

    @app_commands.command(name="list_activity", description="Activity grants submitted to Arc and where they're at.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def list_activity_grants(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        grants = await refresh_grants(gid, "activity_grants", society.activity_grants, await database.rubrics.get_by_id(gid))

        async def pages() -> PageGenerator:
            for event_id, grant in grants.items():
                yield Page(name=f"Event `{event_id}`",
                           value=GRANT_LABELS[grant.status] + (f"\nGrant `{grant.uuid}`" if grant.uuid else ""))
        view = await PaginationView.create(interaction, pages(), title="Activity grants", ephemeral=True,
                                           no_results_msg="No activity grants yet, apply when you run `/event commit`.")
        await view.wait()

    @app_commands.command(name="withdraw_asset",
                          description="Withdraw a purchase's Arc asset grant, only while Arc hasn't approved it.")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def withdraw_asset_grant(self, interaction: Interaction, transaction_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        problem = await withdraw_submission(gid, "asset_grants", transaction_id, society.asset_grants.get(transaction_id),
                                            await database.rubrics.get_by_id(gid))
        if problem:
            await interaction.followup.send(embed=error_embed(problem))
            return
        await interaction.followup.send(embed=success_embed(
            "Asset grant withdrawn. Run `/grant asset` again to resubmit it."))

    @app_commands.command(name="withdraw_activity",
                          description="Withdraw an event's Arc activity grant, only while Arc hasn't approved it.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    async def withdraw_activity_grant(self, interaction: Interaction, event_id: EventIdInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        grant = society.activity_grants.get(event_id)
        if grant is None:
            await interaction.followup.send(embed=error_embed("This event has no activity grant."))
            return
        problem = await withdraw_submission(gid, "activity_grants", event_id, grant, await database.rubrics.get_by_id(gid))
        if problem:
            await interaction.followup.send(embed=error_embed(problem))
            return
        for request in await database.content_requests.list(gid):
            if request.rubric_event_id == event_id and request.activity_grant_submitted:
                await database.content_requests.set_fields(gid, request.id, {"activity_grant_submitted": False})
        await interaction.followup.send(embed=success_embed(
            "Activity grant withdrawn. Re-run `/event commit` with the grant options to submit it again."))

    @app_commands.command(name="budget",
                          description="How much of this year's Arc grant allowance is used and what spending will need.")
    @app_commands.describe(year="Financial year (Default: current)")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def grant_budget(self, interaction: Interaction, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        summary = await grant_summary(interaction.guild.id, year)
        if isinstance(summary, str):
            await interaction.followup.send(embed=error_embed(summary))
            return
        colour = {"ok": Color.green(), "warn": Color.orange(), "over": Color.red()}[summary.level]
        status = {"ok": "Within the allowance", "warn": "Getting close to the allowance",
                  "over": "Over the allowance"}[summary.level]
        embed = Embed(title=f"Arc grant budget · {summary.tier.name} tier", color=colour,
                      description=f"{status}\n{summary.members} active members on Rubric · "
                                  f"limit **${summary.limit:,.0f}** a year")
        embed.add_field(name="Grants received", value=f"${summary.received:,.2f}\n(${summary.remaining:,.2f} left)")
        embed.add_field(name="Spending this year", value=f"${summary.expenses:,.2f}"
                        + (f"\n+${summary.pending_claims:,.2f} pending claims" if summary.pending_claims else ""))
        embed.add_field(name="Grants that spending needs", inline=False,
                        value=f"about **${summary.projected:,.2f}** ({summary.share:.0%} of expenses)"
                              + (f"\n~${summary.uncovered:,.2f} of it won't be covered by Arc" if summary.uncovered else ""))
        embed.set_footer(text=f"Counts every transaction this year, committed or not. Grants are recorded as "
                              f"'{config.arc.grant_category}' income. Limits and share are set in config.yml.")
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="list_funding", description="Arc grant funding: granted, claimed, paid and remaining.")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def grants(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await require_rubric(interaction)) is None:
            return
        try:
            data = await fetch_settlements(rubric.session_id, rubric.society_id)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        embed = Embed(title="Grants", color=Color.blurple())
        for card in data.get("dynamicCards", [])[:6]:
            embed.add_field(name=str(card.get("title", "")) or "-", value=str(card.get("value", "")) or "-")
        for grant in data.get("fundingsummary", [])[:18]:
            embed.add_field(name=f"{grant.get('title', 'Grant')} ({grant.get('granttype', '')})", inline=False,
                            value=f"Granted {grant.get('totalgrant', '-')}, claimed {grant.get('totalclaimgrant', '-')}, "
                                  f"paid {grant.get('totalpaid', '-')}, remaining {grant.get('remainingBalance', '-')} "
                                  f"({grant.get('percentageused', 0)}% used)")
        if not embed.fields:
            embed.description = "No grants."
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(Grant(bot))
