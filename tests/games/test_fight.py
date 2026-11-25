from types import SimpleNamespace
from unittest.mock import AsyncMock

from utils.games import fight


def side(life=1000, combo=0, win=False, ko=False, perfect=False, rounds=0):
    return {"name": "x", "life": life, "lifemax": 1000, "combo": combo, "move": "I",
            "win": win, "ko": ko, "perfect": perfect, "rounds": rounds}


def state(round=1, st=2, over=False, p1=None, p2=None):
    return {"round": round, "state": st, "over": over, "p1": p1 or side(), "p2": p2 or side()}


NAMES = ("Ryu", "Ken")


def test_parse_only_takes_fightlog_lines():
    assert fight.parse('FIGHTLOG {"round": 1}') == {"round": 1}
    assert fight.parse("Check D: We are GOOD") is None
    assert fight.parse("FIGHTLOG {broken") is None


def test_narrate_rounds_hits_and_endings():
    intro = state(st=1)
    assert fight.narrate(intro, state(), NAMES) == ["**round 1**, fight!"]
    hit = fight.narrate(state(), state(p2=side(life=900), p1=side(combo=3)), NAMES)
    assert hit == ["Ryu hits Ken for 100 (3 hit combo)"]
    assert fight.narrate(state(), state(p1=side(life=950)), NAMES) == ["Ken hits Ryu for 50"]
    ko = fight.narrate(state(p2=side(life=10)), state(st=3, p2=side(life=0), p1=side(win=True, ko=True)), NAMES)
    assert ko == ["Ryu hits Ken for 10", "**Ryu** takes round 1 by KO"]
    perfect = fight.narrate(state(), state(st=3, p2=side(win=True, ko=True, perfect=True)), NAMES)
    assert perfect == ["**Ken** takes round 1 with a perfect"]
    assert fight.narrate(state(), state(st=3, p1=side(win=True)), NAMES) == ["**Ryu** takes round 1 on time"]
    assert fight.narrate(state(), state(st=3), NAMES) == ["round 1 is a draw"]
    # life refills between rounds, thats not a hit
    assert fight.narrate(state(st=3, p1=side(life=0)), state(round=2, st=1), NAMES) == []


def test_winner_needs_a_finished_match():
    assert fight.winner(state(over=True, p2=side(rounds=2))) == 1
    assert fight.winner(state(over=True, p1=side(rounds=2), p2=side(rounds=1))) == 0
    assert fight.winner(state(over=True, p1=side(rounds=1), p2=side(rounds=1))) is None
    assert fight.winner(state(over=False, p1=side(rounds=2))) is None
    assert fight.winner(None) is None


def test_split_pool_is_parimutuel():
    bets = {1: (0, 100), 2: (0, 300), 3: (1, 400)}
    assert fight.split_pool(bets, 0) == {1: 200, 2: 600}  # 800 pool shared 1:3
    assert fight.split_pool(bets, 1) == {3: 800}
    assert fight.split_pool(bets, None) == {1: 100, 2: 300, 3: 400}  # draw refunds
    assert fight.split_pool({1: (0, 50)}, 1) == {1: 50}  # nobody backed the winner, refund
    assert sum(fight.split_pool({1: (0, 1), 2: (0, 1), 3: (1, 1)}, 0).values()) <= 3  # never pays more than the pool


def test_fighters_finds_main_defs_including_downloads(tmp_path):
    chars = tmp_path / "chars"
    (chars / "kfm").mkdir(parents=True)
    (chars / "kfm" / "kfm.def").write_text('[Info]\nname = "Kung Fu Man"\ndisplayname = "KFM" ;shown\n')
    (chars / "kfm" / "intro.def").write_text("[Scene]")
    (chars / "odd").mkdir()
    (chars / "odd" / "main.def").write_text('[Info]\nname = "Odd One"\n[Files]\ncns = odd.cns\n')
    (chars / "empty").mkdir()
    (chars / "dl" / "ryu").mkdir(parents=True)
    (chars / "dl" / "ryu" / "ryu.def").write_text('[Info]\nname = "Ryu"\n')
    assert fight.fighters(chars) == ["dl/ryu/ryu.def", "kfm/kfm.def", "odd/main.def"]
    assert fight.display_name("kfm/kfm.def", chars) == "KFM"
    assert fight.display_name("odd/main.def", chars) == "Odd One"
    assert fight.display_name("missing/missing.def", chars) == "missing"


def test_stages_skip_3d_ones(tmp_path):
    for name in ("stage0.def", "stage3d.def", "stage3d.glb"):
        (tmp_path / name).write_text("")
    assert fight.stages(tmp_path) == ["stages/stage0.def"]
    (tmp_path / "dl" / "beach").mkdir(parents=True)
    (tmp_path / "dl" / "beach" / "beach.def").write_text("")
    assert fight.stages(tmp_path) == ["stages/dl/beach/beach.def", "stages/stage0.def"]


def test_stages_skip_defs_the_engine_cant_parse(tmp_path):
    (tmp_path / "ok.def").write_text('[Info]\nname = "Beach;1"\n; a "stray quote in a comment\n')
    (tmp_path / "broken.def").write_text('[Info]\nname = """\t;735\ntime = 2830\n')
    assert fight.stages(tmp_path) == ["stages/ok.def"]


def test_stages_come_out_of_a_pack_with_spr_pointed_beside_them(tmp_path):
    import io
    import zipfile
    from pathlib import PurePosixPath
    from utils.games.fighters import FighterError, extract_stage, stage_defs
    stage = b"[Info]\nname = Beach\n[BGdef]\nspr = stages/Beach Day.sff ; the art\n[BG 1]\nspriteno = 0,0\n"
    data = zip_of({"pack/stages/beach.def": stage, "pack/stages/Beach Day.sff": b"sff", "pack/stages/beach.sff": b"",
                   "pack/chars/ryu/ryu.def": b"", "pack/chars/ryu/ryu.sff": b"", "pack/stages/nobg.def": b"",
                   "pack/stages/nobg.sff": b""})
    archive = zipfile.ZipFile(io.BytesIO(data))
    assert stage_defs(archive.namelist()) == [PurePosixPath("pack/stages/beach.def"), PurePosixPath("pack/stages/nobg.def")]
    assert stage_defs(["Tereon.sff", "1.1/Tereon.def"]) == [PurePosixPath("1.1/Tereon.def")]  # version folders
    folder = extract_stage(archive, tmp_path, PurePosixPath("pack/stages/beach.def"))
    assert sorted(p.name for p in folder.iterdir()) == ["beach.def", "beach_day.sff"]
    assert "spr = beach_day.sff" in (folder / "beach.def").read_text()
    assert (folder / "beach_day.sff").read_bytes() == b"sff"
    try:
        extract_stage(archive, tmp_path, PurePosixPath("pack/stages/nobg.def"))
        raise AssertionError("a .def without [BGdef] isn't a stage")
    except FighterError:
        pass


def zip_of(files: dict[str, bytes]) -> bytes:
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_extract_character_keeps_only_character_files_inside_its_folder(tmp_path):
    from utils.games.fighters import FighterError, extract_character
    data = zip_of({
        "Pack/Ryu/Ryu.def": b"[Info]\nname=Ryu\n[Files]\n", "Pack/Ryu/ryu.sff": b"x", "Pack/Ryu/sub/ryu.cns": b"x",
        "Pack/Ryu/evil.exe": b"x", "Pack/Ryu/../../escape.def": b"x", "Pack/readme.def": b"x",
    })
    folder = extract_character(data, tmp_path)
    got = sorted(str(p.relative_to(tmp_path)).replace("\\", "/") for p in tmp_path.rglob("*") if p.is_file())
    assert folder == tmp_path / "ryu" and got == ["ryu/Ryu.def", "ryu/ryu.sff", "ryu/sub/ryu.cns"]
    for bad in (b"not a zip", zip_of({"a.txt": b"x"}), data):  # last one: already have ryu
        try:
            extract_character(bad, tmp_path)
            raise AssertionError("should refuse")
        except FighterError:
            pass


class Itx:
    def __init__(self, user_id):
        self.user = SimpleNamespace(id=user_id)
        self.sent = []
        self.response = SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), send_modal=AsyncMock())
        self.followup = SimpleNamespace(send=AsyncMock(side_effect=lambda **kw: self.sent.append(kw["embed"].description)))


async def test_lobby_takes_bets_on_one_side_and_closes(monkeypatch):
    from views.gambling import fight as lobby_module
    taken = []

    async def take_bet(user, house, amount):
        taken.append((user, amount))
        return amount <= 1000
    monkeypatch.setattr(lobby_module, "take_bet", take_bet)
    changed = AsyncMock()
    lobby = lobby_module.FightLobbyView(NAMES, 99, changed)

    for raw, want in (("abc", "not a number"), ("1", "bets start at"), ("5000", "not enough coins")):
        itx = Itx(1)
        await lobby.bet(itx, 0, raw)  # type: ignore[arg-type]
        assert want in itx.sent[-1]
    await lobby.bet(Itx(1), 0, "200")  # type: ignore[arg-type]
    await lobby.bet(Itx(1), 0, "1,000")  # type: ignore[arg-type]
    switch = Itx(1)
    await lobby.bet(switch, 1, "100")  # type: ignore[arg-type]
    assert "already backed Ryu" in switch.sent[-1]
    await lobby.bet(Itx(2), 1, "300")  # type: ignore[arg-type]
    assert lobby.bets == {1: (0, 1200), 2: (1, 300)} and lobby.pools() == (1200, 300) and changed.await_count == 3

    await lobby.close()
    late = Itx(3)
    await lobby.bet(late, 1, "100")  # type: ignore[arg-type]
    assert "bets closed" in late.sent[-1] and 3 not in lobby.bets
    assert all(item.disabled for item in lobby.children)  # type: ignore[attr-defined]


def test_repair_stats_resets_a_half_written_file_only(tmp_path):
    fight.repair_stats(tmp_path)
    assert (tmp_path / "stats.json").read_text() == "{}"
    (tmp_path / "stats.json").write_text("")
    fight.repair_stats(tmp_path)
    assert (tmp_path / "stats.json").read_text() == "{}"
    (tmp_path / "stats.json").write_text('{"modes": {}}')
    fight.repair_stats(tmp_path)
    assert (tmp_path / "stats.json").read_text() == '{"modes": {}}'


def test_extract_character_takes_one_named_character_out_of_a_pack(tmp_path):
    from pathlib import PurePosixPath
    from utils.games.fighters import char_roots, extract_character, has_own_art
    data = zip_of({
        "chars/ryu/ryu.def": b"[Files]\nsprite = ryu.sff\nanim = ryu.air\n", "chars/ryu/ryu.sff": b"x",
        "chars/ryu/ryu.air": b"x", "chars/ken/ken.def": b"[Files]\nsprite = ..\\..\\data\\ken.sff\nanim = ken.air\n",
        "chars/ken/ken.air": b"x", "data/ken.sff": b"x",
    })
    import io
    import zipfile
    assert char_roots(zipfile.ZipFile(io.BytesIO(data)).namelist()) == [PurePosixPath("chars/ryu"), PurePosixPath("chars/ken")]
    ken = extract_character(data, tmp_path, PurePosixPath("chars/ken"))
    assert sorted(p.name for p in ken.iterdir()) == ["ken.air", "ken.def"]
    assert not has_own_art(ken / "ken.def")  # sprites live in the game's shared data
    assert has_own_art(extract_character(data, tmp_path) / "ryu.def")


def test_has_own_art_needs_every_listed_file_but_ignores_case_and_stcommon(tmp_path):
    from utils.games.fighters import has_own_art
    (tmp_path / "Sp.st").write_text("x")
    for name in ("a.sff", "a.air", "a.cns"):
        (tmp_path / name).write_text("x")
    base = "[Info]\nname = a\n[Files]\nsprite = a.sff\nanim = a.air\ncns = a.cns\nst = sp.st ; comment\nstcommon = common1.cns\n"
    (tmp_path / "a.def").write_text(base)
    assert has_own_art(tmp_path / "a.def")
    (tmp_path / "a.def").write_text(base + "st2 = ../../data/MKP/bmoves.st\n")  # crashed the engine on load
    assert not has_own_art(tmp_path / "a.def")


def test_crawl_keeps_pages_on_the_site_or_mugen_sites_and_remembers_them(tmp_path):
    import random
    from utils.games.fighters import Crawl
    crawl = Crawl(tmp_path)
    crawl.visit("https://site.com/chars/index.html", """
        <a href="Ryu.html">ryu</a> <a href='/stages/'>stages</a> <a href="https://other.com/x.html">off site</a>
        <a href="https://www.MugenFreeForAll.com/t/123">mugen site</a> <img href="logo.png"> <a href="#top">top</a>
        <a href="https://www.mediafire.com/file/abc/ken.zip/file">file</a> <a href="/feeds/posts/default">feed</a>
        <a href="https://www.site.com/stages/">same page with www.</a>""")
    assert crawl.frontier == {"https://site.com/chars/Ryu.html", "https://site.com/stages/",
                              "https://mugenfreeforall.com/t/123"}
    crawl.save()
    again = Crawl(tmp_path)
    assert again.frontier == crawl.frontier and "https://site.com/chars/index.html" in again.seen
    assert again.visit("https://site.com/chars/Ryu.html", '<a href="index.html">back</a>') == []
    assert "https://site.com/chars/Ryu.html" not in again.frontier
    assert "https://site.com/chars/index.html" not in again.frontier  # already been
    assert Crawl(tmp_path / "nothing").pick(["seed"], random.Random(0)) == "seed"


def test_make_room_drops_the_oldest_downloads(tmp_path, monkeypatch):
    import os
    from utils.games import fighters
    monkeypatch.setattr(fighters, "MAX_ROSTER", 3)
    for age, name in enumerate(["new", "mid", "old"]):
        (tmp_path / name).mkdir()
        os.utime(tmp_path / name, (1000 - age, 1000 - age))
    fighters.make_room(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mid", "new"]


def test_matchups_skip_stock_fighters_once_two_are_downloaded(monkeypatch):
    import random
    monkeypatch.setattr(fight, "stages", lambda: ["stages/a.def"])
    monkeypatch.setattr(fight, "fighters", lambda: ["dl/a/a.def", "kfm/kfm.def", "kfm720/kfm720.def"])
    assert len({c for seed in range(20) for c in fight.pick_matchup(random.Random(seed))[0]}) == 3  # stock still in play
    monkeypatch.setattr(fight, "fighters", lambda: ["dl/a/a.def", "dl/b/b.def", "kfm/kfm.def", "kfm720/kfm720.def"])
    for seed in range(20):
        assert set(fight.pick_matchup(random.Random(seed))[0]) == {"dl/a/a.def", "dl/b/b.def"}
    # 2v2 needs four, so the stock ones fill in until four are downloaded
    chars, stage = fight.pick_matchup(random.Random(0), size=2)
    assert len(set(chars)) == 4 and stage == "stages/a.def"
    monkeypatch.setattr(fight, "fighters", lambda: ["dl/a/a.def", "dl/b/b.def", "kfm/kfm.def"])
    assert fight.pick_matchup(random.Random(0), size=2) is None


def test_narrate_2v2_names_teams_and_their_hits():
    names = ["Ryu", "Ken", "Chun", "Guile"]  # p1 & p3 against p2 & p4
    start = {**state(), "p3": side(), "p4": side()}
    hit = fight.narrate(start, {**start, "p4": side(life=880), "p3": side(combo=2)}, names)
    assert hit == ["Ryu & Chun hit Guile for 120 (2 hit combo)"]
    won = fight.narrate(start, {**start, "state": 3, "p2": side(win=True), "p4": side(win=True, ko=True)}, names)
    assert won == ["**Ken & Guile** take round 1 by KO"]


def test_matchups_rest_whoever_fought_lately(monkeypatch):
    import random
    monkeypatch.setattr(fight, "stages", lambda: ["stages/dl/a/a.def", "stages/dl/b/b.def"])
    monkeypatch.setattr(fight, "fighters", lambda: [f"dl/{c}/{c}.def" for c in "abcdef"])
    fight.RECENT_FIGHTERS.clear()
    fight.RECENT_STAGES.clear()
    rng = random.Random(0)
    first, second, third = (fight.pick_matchup(rng) for _ in range(3))
    assert len(set(first[0] + second[0] + third[0])) == 6  # nobody back until everyone's had a go
    assert first[1] != second[1]
    assert fight.pick_matchup(rng, size=2) is not None  # all resting, so everyone's back in


def test_pickfight_choices_match_name_or_path():
    from cogs.games.gambling import matching
    options = ["dl/gojo/Gojo.def", "dl/ryu/ryu.def"]
    found = matching(options, "goj", lambda c: {"dl/gojo/Gojo.def": "Satoru Gojo"}.get(c, "Ryu"))
    assert [(c.name, c.value) for c in found] == [("Satoru Gojo", "dl/gojo/Gojo.def")]
    assert [c.value for c in matching(options, "RYU", lambda c: "x")] == ["dl/ryu/ryu.def"]


async def test_add_takes_a_fighter_from_a_file_and_says_why_when_it_cant(tmp_path):
    import pytest
    from utils.games.fighters import Downloader, FighterError, char_roots, extract_character, usable_fighter
    downloader = Downloader([], char_roots, extract_character, usable_fighter)
    good, broken, junk = tmp_path / "ryu.zip", tmp_path / "ken.zip", tmp_path / "notes.zip"
    good.write_bytes(zip_of({"ryu/ryu.def": b"[Files]\nsprite = ryu.sff\nanim = ryu.air\n", "ryu/ryu.sff": b"x",
                             "ryu/ryu.air": b"x"}))
    broken.write_bytes(zip_of({"ken/ken.def": b"[Files]\nsprite = ../data/ken.sff\nanim = ken.air\n", "ken/ken.air": b"x"}))
    junk.write_bytes(b"not an archive")
    target = tmp_path / "dl"
    assert (await downloader.add(target, file=good)) == target / "ryu"
    with pytest.raises(FighterError, match="couldn't load"):
        await downloader.add(target, file=broken)
    assert not (target / "ken").exists()
    with pytest.raises(FighterError):
        await downloader.add(target, file=junk)


def test_search_matching_ignores_case_spaces_and_url_escapes():
    import random
    from utils.games.fighters import choose, matcher
    goku = matcher("Goku SSJ2")
    assert goku("chars/goku_ssj2") and goku("https://x.com/file/Goku+SSJ2.rar") and not goku("chars/goku")
    assert choose(["ryu.html", "goku-ssj2-hd.html", "ken.html"], random.Random(0), goku) == "goku-ssj2-hd.html"
    assert choose(["ryu.html"], random.Random(0), goku) == "ryu.html"  # nothing matches, anything goes


def test_matchups_put_new_downloads_in_and_fill_from_old(monkeypatch):
    import random
    monkeypatch.setattr(fight, "stages", lambda: ["stages/dl/a/a.def"])
    monkeypatch.setattr(fight, "fighters", lambda: [f"dl/{c}/{c}.def" for c in "abcdef"])
    fight.RECENT_FIGHTERS.clear()
    for seed in range(10):
        chars, _ = fight.pick_matchup(random.Random(seed), size=2, new=["dl/e/e.def", "dl/f/f.def", "dl/gone/gone.def"])
        assert {"dl/e/e.def", "dl/f/f.def"} <= set(chars) and len(set(chars)) == 4
    chars, _ = fight.pick_matchup(random.Random(0), new=["dl/a/a.def", "dl/b/b.def"])
    assert set(chars) == {"dl/a/a.def", "dl/b/b.def"}  # all new, even though they just fought


# a mugenfreeforall topic as it comes: tools in the menu and again in the mobile drawer, the download in the post
TOOL = "http://www.mediafire.com/file/abc/Fighter_Factory.zip"
TOPIC = f"""<nav><a href='{TOOL}'>FF</a><a href='https://x.deviantart.com/mugenfreeforall'>da</a></nav>
<div id='elMobileDrawer'><a href='{TOOL}'>FF</a></div>
<article><div data-role='commentContent'><p>Chun-Li!</p>
<a href='https://www.dropbox.com/scl/fi/xyz/chunli.rar?rlkey=k&amp;dl=0'>Download</a></div>
<div data-role='reactionBlurb'><a href='https://mugenfreeforall.com/topic/1-chunli/?do=showReactionsComment&amp;comment=2'>1</a></div>
</article>"""
FEED = """<rss><channel><link>https://mugenfreeforall.com/rss/2-releases.xml/</link>
<item><title>Chun-Li</title><link><![CDATA[https://mugenfreeforall.com/topic/1-chunli/?do=findComment&comment=5]]></link></item>
</channel></rss>"""


def fake_web(monkeypatch, pages: dict[str, str]):
    from utils.games import fighters
    asked = []

    async def get_text(session, url, retries=2):
        asked.append(url)
        return pages[url]

    async def sized(session, url):
        asked.append(url)
        return url, 1000
    monkeypatch.setattr(fighters, "get_text", get_text)
    monkeypatch.setattr(fighters, "sized", sized)
    return asked


async def test_forum_topics_give_the_posts_download_not_the_menus_tools(monkeypatch, tmp_path):
    import random
    from utils.games.fighters import Crawl, Downloader
    asked = fake_web(monkeypatch, {"https://mugenfreeforall.com/topic/1-chunli/": TOPIC})
    zips = await Downloader([], None, None).zips(None, "https://mugenfreeforall.com/topic/1-chunli/", set(),
                                                 random.Random(0), Crawl(tmp_path))
    assert [url for _, url, _ in zips] == ["https://www.dropbox.com/scl/fi/xyz/chunli.rar?rlkey=k&dl=1"]
    assert TOOL not in asked


async def test_release_feeds_lead_to_the_topics_download(monkeypatch, tmp_path):
    import random
    from utils.games.fighters import Crawl, Downloader
    fake_web(monkeypatch, {"https://mugenfreeforall.com/rss/2-releases.xml/": FEED,
                           "https://mugenfreeforall.com/topic/1-chunli/": TOPIC})
    zips = await Downloader([], None, None).zips(None, "https://mugenfreeforall.com/rss/2-releases.xml/", set(),
                                                 random.Random(0), Crawl(tmp_path))
    assert [key for key, _, _ in zips] == ["https://www.dropbox.com/scl/fi/xyz/chunli.rar?rlkey=k&dl=0"]


async def test_blogger_feeds_pick_a_characters_post_over_a_whole_game(monkeypatch, tmp_path):
    import random
    from utils.games import fighters
    posts = {"feed": {"openSearch$totalResults": {"$t": "2"}, "entry": [
        {"title": {"$t": "Naruto Storm - Game"}, "content": {"$t": "<a href='https://x.com/game.zip'>dl</a>"}},
        {"title": {"$t": "Sasuke - Fafan"},
         "content": {"$t": "<a href='https://drive.google.com/file/d/SASUKE/view'>dl</a>"}}]}}

    async def get_json(session, url, **params):
        return posts
    monkeypatch.setattr(fighters, "get_json", get_json)
    fake_web(monkeypatch, {})
    for seed in range(5):
        zips = await fighters.Downloader([], None, None).zips(
            None, "https://www.mugendb.com/feeds/posts/default", set(), random.Random(seed), fighters.Crawl(tmp_path))
        assert [key for key, _, _ in zips] == ["https://drive.google.com/file/d/SASUKE"]
