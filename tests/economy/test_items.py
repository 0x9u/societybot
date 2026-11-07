from config import config
from utils.economy.detect import get_keyword_count
from utils.economy.farm import CROPS, GOLDEN_MULTIPLIER, golden_id
from utils.economy.items import ITEMS, COLLECTIBLES, PADLOCK, collectible, get_item_by_id, get_item_by_name


def test_lookup_by_id_and_name():
    assert get_item_by_id("padlock") is PADLOCK
    assert get_item_by_id("nope") is None
    assert get_item_by_name("PadLock") is PADLOCK  # case insensitive
    assert get_item_by_name("") is None and get_item_by_name("pad") is None


def test_ids_and_names_unique():
    # lookups return the first match, so a duplicate would hide an item
    assert len({i.id for i in ITEMS}) == len(ITEMS)
    assert len({i.name.lower() for i in ITEMS}) == len(ITEMS)


def test_collectibles_are_not_buyable():
    item = collectible("x", "x", "d", 7, "rare")
    assert (item.buyable, item.cost, item.level_requirement, item.sell, item.rarity) == (False, 0, 0, 7, "rare")
    assert all(not c.buyable and c.sell > 0 for c in COLLECTIBLES)


def test_golden_crops_sell_for_more():
    for crop_id, crop in CROPS.items():
        assert get_item_by_id(golden_id(crop_id)).sell == crop.sell * GOLDEN_MULTIPLIER  # type: ignore[union-attr]


def test_keyword_count():
    assert get_keyword_count("") == 0
    keyword = config.keywords[0]
    assert get_keyword_count(f"{keyword} hi {keyword}") >= 2


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
