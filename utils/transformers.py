from discord import app_commands, Interaction
from datetime import datetime

class DateTimeTransformer(app_commands.Transformer):
    async def transform(self, interaction: Interaction, value: str) -> datetime.datetime:
        try:
            return datetime.datetime.strptime(value, "%Y-%m-%d %H:%M")
        except ValueError:
            raise app_commands.TransformerError(value, self.type, self)

type DateTimeInput = app_commands.Transform[str, DateTimeTransformer]
