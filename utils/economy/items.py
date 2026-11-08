from discord import Interaction, app_commands
from pydantic import BaseModel, ConfigDict
from dataclasses import dataclass

from database import database

import time

from utils.economy.farm import CROPS, GOLDEN_MULTIPLIER, golden_id

MINUTES = 60

@dataclass(frozen=True)
class Tycoon:
    name: str
    coins: int  # paid per tycoon owned each collect
    rate: int  # seconds between collects
    item_cost: int
    item_description: str
    item_level_requirement: int

# ids come from the position (tycoon_items_0...) and are saved on users, only ever append
TYCOONS: list[Tycoon] = [
    Tycoon(name="Femboy", coins=10, rate=int(1.5 * MINUTES), item_cost=10,
           item_description="A femboy to aid your tycoon", item_level_requirement=1),
    Tycoon(name="Milk Farms", coins=50, rate=1 * MINUTES, item_cost=50,
           item_description="A milk farm to aid your tycoon", item_level_requirement=2),
    Tycoon(name="Cookie Factories", coins=75, rate=2 * MINUTES, item_cost=75,
           item_description="A cookie factory to aid your tycoon", item_level_requirement=3),
    Tycoon(name="Femboy Maid Cafes", coins=100, rate=5 * MINUTES, item_cost=100,
           item_description="A femboy maid cafe to aid your tycoon", item_level_requirement=4),
    Tycoon(name="Thrift Stores", coins=400, rate=5 * MINUTES, item_cost=2_500,
           item_description="A thrift store full of hidden gems", item_level_requirement=5),
    Tycoon(name="Bubble Tea Shops", coins=1_000, rate=10 * MINUTES, item_cost=7_500,
           item_description="A bubble tea shop with a queue out the door", item_level_requirement=7),
    Tycoon(name="Cosplay Studios", coins=2_500, rate=20 * MINUTES, item_cost=18_000,
           item_description="A cosplay studio making costumes to order", item_level_requirement=9),
    Tycoon(name="Retro Arcades", coins=5_000, rate=30 * MINUTES, item_cost=45_000,
           item_description="A neon arcade full of high scores", item_level_requirement=11),
    Tycoon(name="Fashion Labels", coins=12_000, rate=60 * MINUTES, item_cost=100_000,
           item_description="Your own fashion label, thigh highs sell out every drop", item_level_requirement=13),
    Tycoon(name="Idol Agencies", coins=30_000, rate=120 * MINUTES, item_cost=250_000,
           item_description="An idol agency with sold out tours", item_level_requirement=15),
]

class Item(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, extra="forbid", populate_by_name=True, frozen=True)

    id: str
    name: str
    description: str
    level_requirement: int
    cost: int
    sell: int | None
    # found by fishing/hunting/digging instead of bought
    buyable: bool = True
    rarity: str = "common"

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

    def __init__(self, i: int, tycoon: Tycoon):
        super().__init__(id=f"tycoon_items_{i}", name=tycoon.name, description=tycoon.item_description,
                         level_requirement=tycoon.item_level_requirement, cost=tycoon.item_cost, sell=tycoon.item_cost // 2, tycoon_id=i)  # pyright: ignore[reportCallIssue]  # pydantic takes subclass fields

    async def on_use(self, interaction: Interaction, amount: int):
        user_data = await database.users.get_by_id(interaction.user.id)
        
        prev = user_data.tycoon.get(str(self.tycoon_id), 0)
        
        user_data.tycoon[str(self.tycoon_id)] = prev + amount

        if prev == 0:
            user_data.tycoon_next_collect[str(self.tycoon_id)] = int(time.time()) + TYCOONS[self.tycoon_id].rate
        
        await database.users.update_by_id(user_data.id, user_data)
        
# todo: add kfc as item


RARITY_EMOJI = {"common": "⚪", "uncommon": "🟢", "rare": "🔵", "epic": "🟣", "legendary": "🟠", "mythic": "🌈"}

def collectible(id: str, name: str, description: str, sell: int, rarity: str) -> Item:
    return Item(id=id, name=name, description=description, level_requirement=0, cost=0, sell=sell,
                buyable=False, rarity=rarity)

# kept after the buyable items so shop indexes (#1, #2...) don't shift
COLLECTIBLES: list[Item] = [
    collectible("old_boot", "waterlogged boot", "been at the bottom of the lake for years", 5, "common"),
    collectible("goldfish", "goldfish", "small, orange, unbothered", 40, "uncommon"),
    collectible("thigh_high_socks", "striped thigh highs", "a classic, soft and warm", 500, "rare"),
    collectible("golden_koi", "golden koi", "said to bring luck to whoever catches it", 1500, "epic"),
    collectible("kraken_tentacle", "kraken tentacle", "proof the stories were true", 12000, "mythic"),
    collectible("rabbit", "wild rabbit", "quick, quiet and very soft", 30, "uncommon"),
    collectible("cat_ears", "cat ear headband", "someone must be missing these", 400, "rare"),
    collectible("unicorn_horn", "unicorn horn", "spiralled and faintly glowing", 4000, "legendary"),
    collectible("blahaj", "blahaj", "the rarest plush shark there is", 15000, "mythic"),
    collectible("bottle_cap", "bottle cap", "rusted right through", 3, "common"),
    collectible("fossil", "ammonite fossil", "millions of years old", 60, "uncommon"),
    collectible("treasure_chest", "treasure chest", "packed with old coins", 750, "rare"),
    collectible("ancient_crown", "ancient crown", "gold, jewels and centuries of dust", 4000, "legendary"),
    collectible("meteorite", "meteorite", "a piece of another world", 10000, "mythic"),
    # crafted, see RECIPES in utils/economy.py
    collectible("lucky_charm", "four-leaf clover", "doubles rare finds while you hold one", 150, "rare"),
    collectible("femboy_outfit", "complete fit", "thigh highs and ears as a matching set, collectors love it", 2500, "epic"),
]

# stops one rob, also craftable
PADLOCK = Item(id="padlock", name="padlock", description="blocks the next rob on you, then breaks",
               level_requirement=0, cost=500, sell=250)

# harvested on /farm, a rare golden one sells for much more
CROP_ITEMS: list[Item] = [
    item
    for crop_id, crop in CROPS.items()
    for item in (collectible(crop_id, crop.name, f"freshly harvested {crop.name}", crop.sell, "common"),
                 collectible(golden_id(crop_id), f"golden {crop.name}", f"a shimmering golden {crop.name}, very rare",
                             crop.sell * GOLDEN_MULTIPLIER, "epic"))
]

ITEMS: list[Item] = [
    # Blahj(),
    Milk(),
    *list(TycoonItem(i, tycoon_item)
     for i, tycoon_item in enumerate(TYCOONS)),
    PADLOCK,
    *COLLECTIBLES,
    *CROP_ITEMS,
]


def get_item_by_id(id: str) -> Item | None:
    return next((item for item in ITEMS if item.id == id), None)


async def item_autocomplete(interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
    # what you own first, then the rest, so long names never need typing
    owned = (await database.users.get_by_id(interaction.user.id)).inventory
    items = sorted(ITEMS, key=lambda item: item.id not in owned)
    return [app_commands.Choice(name=f"{RARITY_EMOJI[item.rarity]} {item.name}"
                                     + (f" (x{owned[item.id]})" if item.id in owned else ""), value=item.name)
            for item in items if current.lower() in item.name.lower()][:25]


def get_item_by_name(name: str) -> Item | None:
    return next((item for item in ITEMS if item.name.lower() == name.lower()), None)


