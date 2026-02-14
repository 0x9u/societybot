from discord import Interaction
from pydantic import BaseModel, ConfigDict

from config import config, TycoonConfig

from database import database

from typing import Optional

import time

class Item(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, extra="forbid", populate_by_name=True, frozen=True)

    id: str
    name: str
    description: str
    level_requirement: int
    cost: int
    sell: Optional[int]

    async def on_use(self, interaction: Interaction, amount: int):
        pass


class Blahj(Item):
    def __init__(self):
        super().__init__(id="blahj", name="blahj",
                         description="increases the chance to rob someone", level_requirement=0, cost=10, sell=5)

    async def on_use(self, interaction: Interaction, amount: int):
        pass


class Milk(Item):
    def __init__(self):
        super().__init__(id="milk", name="milk",
                         description="increases bank limit by 100", level_requirement=0, cost=50, sell=25)

    async def on_use(self, interaction: Interaction, amount: int):
        user_data = await database.users.get_by_id(interaction.user.id)

        user_data.bank_limit += 100 * amount

        await database.users.update_by_id(user_data.id, user_data)


class TycoonItem(Item):
    tycoon_id: int

    def __init__(self, i: int, tycoon: TycoonConfig):
        super().__init__(id=f"tycoon_items_{i}", name=tycoon.name, description=tycoon.item_description,
                         level_requirement=tycoon.item_level_requirement, cost=tycoon.item_cost, sell=tycoon.item_cost // 2, tycoon_id=i)

    async def on_use(self, interaction: Interaction, amount: int):
        user_data = await database.users.get_by_id(interaction.user.id)
        
        prev = user_data.tycoon.get(str(self.tycoon_id), 0)
        
        user_data.tycoon[str(self.tycoon_id)] = prev + amount

        if prev == 0:
            user_data.tycoon_next_collect[str(self.tycoon_id)] = int(time.time()) + config.tycoon_items[self.tycoon_id].rate
        
        await database.users.update_by_id(user_data.id, user_data)
        
# todo: add kfc as item


ITEMS: list[Item] = [
    # Blahj(),
    Milk(),
    *list(TycoonItem(i, tycoon_item)
     for i, tycoon_item in enumerate(config.tycoon_items))
]


def get_item_by_id(id: str) -> Optional[Item]:
    return next((item for item in ITEMS if item.id == id), None)


def get_item_by_name(self, name: str) -> Optional[Item]:
    return next((item for item in ITEMS if item.name == name.lower()), None)


TYCOONS = config.tycoon_items
