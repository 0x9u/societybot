import traceback
from dataclasses import dataclass, field

from discord import (
    Attachment,
    ButtonStyle,
    Color,
    Embed,
    File,
    Interaction,
    Member,
    SelectOption,
    TextStyle,
    User,
)
from discord.ui import Button, FileUpload, Label, Modal, Select, TextInput, View, button

from io import BytesIO

from utils.email import EMAIL_REGEX
from utils.embeds import error_embed
from utils.rubric_forms import build_grant_response

import logging

CATEGORY_LABELS = [
    "Performance",
    "Other",
    "Training",
    "Sport",
    "Social Event",
    "Religious",
    "Presentation/Lecture",
    "Outdoors",
    "Online",
    "Meeting",
    "Meet and Greet",
    "Information Session",
    "Health",
    "Games",
    "Fundraising",
    "Competition",
    "Class/Training/Workshop",
    "Networking",
]

CATEGORY_OPTIONS = [SelectOption(label=label) for label in CATEGORY_LABELS]

@dataclass
class Submission:
    event_id: int
    user: User | Member
    full_name: str = ""
    email: str = ""
    category: str = ""
    description: str = ""
    receipts: list[BytesIO] = field(default_factory=list)
    activity_photo: Attachment | None = None
    event_marketing: Attachment | None = None


async def _report_error(interaction: Interaction, error: Exception) -> None:
    embed = error_embed("Oops! Something went wrong while processing your submission.")
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=True)
    logging.error(f"Error in rubric activity form submission: {error}")
    logging.error(traceback.format_exc())


class SubmissionModalPart1(Modal, title="Event Submission (1/2)"):
    # TODO: Support joint clubs details (extra textbox field)
    full_name = TextInput(
        label="Full name",
        style=TextStyle.short,
        placeholder="Jane Doe",
        max_length=100,
    )
    
    email = TextInput(
            label="Email",
            style=TextStyle.short,
            placeholder="jane@example.com",
            max_length=320,
    )
    
    category = Label(
        text="Category",
        description="Pick the category that best fits the activity.",
        component=Select(
            placeholder="Choose a category...",
            options=CATEGORY_OPTIONS,
            min_values=1,
            max_values=1,
        ),
    )
    description = Label(
        text="Description",
        description="Describe the event/activity.",
        component=TextInput(
            style=TextStyle.paragraph,
            placeholder="What is this event about?",
            max_length=2000,
        ),
    )
    
    def __init__(self, event_id: int):
        self.event_id = event_id
        super().__init__()

    async def on_submit(self, interaction: Interaction):
        assert isinstance(self.full_name.component, TextInput)
        assert isinstance(self.email.component, TextInput)
        assert isinstance(self.category.component, Select)
        assert isinstance(self.description.component, TextInput)
        
        email_value = self.email.component.value.strip()
        if not EMAIL_REGEX.match(email_value):
            await interaction.response.send_message(
                "That email doesn't look valid. Please run the command again.",
                ephemeral=True,
            )
            return

        submission = Submission(
            event_id=self.event_id,
            user=interaction.user,
            full_name=self.full_name.component.value.strip(),
            email=email_value,
            category=self.category.component.values[0],
            description=self.description.component.value.strip(),
        )

        await interaction.response.send_message(
            "**Part 1 saved.** Tap below to upload your receipts, activity photo "
            "and event marketing image to finish.",
            view=ContinueView(submission),
            ephemeral=True,
        )

    async def on_error(self, interaction: Interaction, error: Exception):
        await _report_error(interaction, error)


class ContinueView(View):
    def __init__(self, submission: Submission):
        super().__init__(timeout=600) # 10 mins
        self.submission = submission

    @button(label="Continue to file uploads and misc (2/2)", style=ButtonStyle.primary)
    async def continue_button(self, interaction: Interaction, _button: Button):
        if interaction.user.id != self.submission.user.id:
            await interaction.response.send_message(
                "This isn't your submission.", ephemeral=True
            )
            return
        await interaction.response.send_modal(SubmissionModalPart2(self.submission))


class SubmissionModalPart2(Modal, title="Event Submission (2/2)"):
    # TODO: support overseas receipts, support alcohol (god I love alcohol)
    
    attendance_fees = TextInput(
        label="Attendance Fees, if no charges write 'free'",
        style=TextStyle.short,
        placeholder="$0.00 (AUD)",
        max_length=100,
    )
    
    activity_photo = Label(
        text="Activity Photo",
        description="One photo from the activity.",
        component=FileUpload(
            custom_id="activity_photo",
            min_values=1,
            max_values=1,
            required=True,
        ),
    )
    event_marketing = Label(
        text="Event Marketing",
        description="One marketing image / flyer for the event.",
        component=FileUpload(
            custom_id="event_marketing",
            min_values=1,
            max_values=1,
            required=True,
        ),
    )

    def __init__(self, submission: Submission):
        self.submission = submission
        super().__init__()

    async def on_submit(self, interaction: Interaction):
        assert isinstance(self.receipts.component, FileUpload)
        assert isinstance(self.activity_photo.component, FileUpload)
        assert isinstance(self.event_marketing.component, FileUpload)

        self.submission.receipts = list(self.receipts.component.values)
        photo_vals = self.activity_photo.component.values
                
        marketing_vals = self.event_marketing.component.values
        self.submission.activity_photo = photo_vals[0] if photo_vals else None
        self.submission.event_marketing = marketing_vals[0] if marketing_vals else None
        
        # TODO: validate activity photo and event marketing are pdf or png or jpg

        await self._finalize(interaction)

    async def _finalize(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        s = self.submission

        files: list[File] = []
        for i, att in enumerate(s.receipts, start=1):
            files.append(await att.to_file(filename=f"receipt_{i}_{att.filename}"))
        if s.activity_photo:
            files.append(await s.activity_photo.to_file(filename=f"activity_{s.activity_photo.filename}"))
        if s.event_marketing:
            files.append(await s.event_marketing.to_file(filename=f"marketing_{s.event_marketing.filename}"))

        embed = Embed(title="New Event Submission", color=Color.blurple())
        embed.add_field(name="Full Name", value=s.full_name or "(empty)", inline=True)
        embed.add_field(name="Email", value=s.email or "(empty)", inline=True)
        embed.add_field(name="Category", value=s.category or "(empty)", inline=True)
        embed.add_field(
            name="Description",
            value=(s.description[:1021] + "...") if len(s.description) > 1024 else (s.description or "(empty)"),
            inline=False,
        )
        embed.add_field(name="Receipts", value=f"{len(s.receipts)} file(s)", inline=True)
        embed.set_footer(text=f"Submitted by {s.user} | {s.user.id}")
        embed.timestamp = interaction.created_at
        
        await interaction.followup.send(embed=embed, files=files[:10], view=ConfirmView)
        for i in range(10, len(files), 10):
            await interaction.followup.send(files=files[i:i + 10])
        
    async def on_error(self, interaction: Interaction, error: Exception):
        await _report_error(interaction, error)

class ConfirmView(View):
    def __init__(self, submission: Submission):
        super().__init__(timeout=600)
        self.submission = submission

    @button(label="Continue to file uploads and misc (2/2)", style=ButtonStyle.primary)
    async def continue_button(self, interaction: Interaction, button: Button):
        if interaction.user.id != self.submission.user.id:
            await interaction.response.send_message(
                "This isn't your submission.", ephemeral=True
            )
            return
        await interaction.response.send_modal(SubmissionModalPart2(self.submission))
