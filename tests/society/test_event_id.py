import asyncio

import pytest
from discord.ext import commands

from utils.society.society import EventIdTransformer


def test_event_ids_have_one_spelling():
    t = EventIdTransformer()
    assert asyncio.run(t.transform(None, "0777")) == asyncio.run(t.transform(None, " 777")) == "777"  # type: ignore[arg-type]
    with pytest.raises(commands.BadArgument):
        asyncio.run(t.transform(None, "abc"))  # type: ignore[arg-type]
