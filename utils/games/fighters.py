import asyncio
import contextlib
import io
import json
import logging
import posixpath
import random
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from functools import partial
from pathlib import Path, PurePosixPath
from html import unescape
from urllib.parse import parse_qs, quote, quote_plus, unquote_plus, urljoin, urlparse

import aiohttp

SEARCH = "https://archive.org/advancedsearch.php"
METADATA = "https://archive.org/metadata/{}"
DOWNLOAD = "https://archive.org/download/{}/{}"
# file hosts turn away clients that don't look like a browser
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; societybot-fighters/1.0)"}
MAX_UNPACKED = 200 * 1024 * 1024
MAX_FILES = 3000
MAX_ARCHIVE = 250 * 1024 * 1024  # rar/7z come down whole, enough for a small bundle, not a full game
MAX_ROSTER = 300
TRIED = ".tried.json"
# what a character is made of, nothing that runs
CHAR_FILE = re.compile(r"\.(def|cns|st\w{0,3}|cmd|air|sff|snd|act|fnt|zss|txt|pal|dat)$", re.IGNORECASE)


class FighterError(Exception):
    pass


FETCH_ERRORS = (FighterError, zipfile.BadZipFile, aiohttp.ClientError, OSError, TimeoutError, KeyError, ValueError)


def safe_name(name: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "_", name.lower()).strip("_")[:40] or "fighter"


def char_roots(names: list[str]) -> list[PurePosixPath]:
    # the .def named after its folder is the character, others are intros/endings
    defs = [PurePosixPath(n) for n in names if n.lower().endswith(".def")]
    roots = list(dict.fromkeys(d.parent for d in defs if d.stem.lower() == d.parent.name.lower()))
    return roots or ([defs[0].parent] if defs else [])


def extract_character(source: bytes | zipfile.ZipFile, target: Path, root: PurePosixPath | None = None) -> Path:
    try:
        archive = source if isinstance(source, zipfile.ZipFile) else zipfile.ZipFile(io.BytesIO(source))
    except zipfile.BadZipFile as e:
        raise FighterError("not a zip") from e
    with archive:
        everything = [(e, e.filename.replace("\\", "/")) for e in archive.infolist() if not e.is_dir()]
        if root is None:
            roots = char_roots([name for _, name in everything])
            if not roots:
                raise FighterError("no .def in it")
            root = roots[0]
        # only the character's own files, a pack holds hundreds of others
        entries = [(e, PurePosixPath(n)) for e, n in everything
                   if not root.parts or PurePosixPath(n).parts[:len(root.parts)] == root.parts]
        if len(entries) > MAX_FILES or sum(e.file_size for e, _ in entries) > MAX_UNPACKED:
            raise FighterError("too big unpacked")
        # a zip with the character loose at its top is named after its .def
        folder = target / safe_name(root.name or next(
            (PurePosixPath(n).stem for _, n in everything if n.lower().endswith(".def")), "fighter"))
        if folder.exists():
            raise FighterError("already have one by that name")
        wrote = 0
        for entry, path in entries:
            relative = PurePosixPath(*path.parts[len(root.parts):])
            if (not relative.parts or relative.is_absolute() or ".." in relative.parts
                    or not CHAR_FILE.search(relative.name)):
                continue
            out = (folder / relative).resolve()
            if not out.is_relative_to(folder.resolve()):
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(archive.read(entry))
            wrote += 1
        if not wrote:
            raise FighterError("nothing usable in it")
    return folder


def has_own_art(char: Path) -> bool:
    # characters cut out of a full game point at its shared data and crash the engine on load. stcommon falls
    # back to the engine's own, names match without case like the engine does
    found, section = {}, ""
    for raw in char.read_text(errors="ignore").splitlines():
        line = raw.split(";", 1)[0].strip()
        if line.startswith("["):
            section = line.lower()
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().lower(), value.strip().strip('"').replace("\\", "/")
        if section == "[files]" and value and key != "stcommon":
            found.setdefault(key, value)
    folder = char.parent
    have = {p.relative_to(folder).as_posix().lower() for p in folder.rglob("*") if p.is_file()}
    return {"sprite", "anim"} <= found.keys() and all(
        posixpath.normpath(v).lower() in have for v in found.values())


def load_tried(target: Path) -> set[str]:
    try:
        return set(json.loads((target / TRIED).read_text()))
    except (OSError, ValueError):
        return set()


def save_tried(target: Path, tried: set[str]) -> None:
    (target / TRIED).write_text(json.dumps(sorted(tried)))


async def get_json(session: aiohttp.ClientSession, url: str, **params) -> dict:
    async with session.get(url, params=params) as response:
        response.raise_for_status()
        return await response.json(content_type=None)


class RemoteFile(io.RawIOBase):
    # range requests let zipfile take one character out of a gigabyte pack

    def __init__(self, url: str, size: int):
        self.url, self.size, self.pos = url, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = (offset, self.pos + offset, self.size + offset)[whence]
        return self.pos

    def readinto(self, buffer) -> int:
        if self.pos >= self.size:
            return 0
        end = min(self.pos + len(buffer), self.size) - 1
        request = urllib.request.Request(self.url, headers={**HEADERS, "Range": f"bytes={self.pos}-{end}"})
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 206:
                raise FighterError("server ignored the range")  # reading on would stream the whole pack
            self.url = response.url  # skips archive.org's redirect next time
            data = response.read(end - self.pos + 1)
        buffer[:len(data)] = data
        self.pos += len(data)
        return len(data)


def open_remote_zip(url: str, size: int) -> zipfile.ZipFile:
    # big buffer: a character's files sit together in the zip, so they come down in a request or two
    return zipfile.ZipFile(io.BufferedReader(RemoteFile(url, size), 4 * 1024 * 1024))


def unpack(source: Path, into: Path) -> None:
    try:
        run = partial(subprocess.run, stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=True)
        listing = run(["7zz", "l", "-slt", str(source)], text=True).stdout  # stdin closed: a password fails
        if sum(int(line[7:]) for line in listing.splitlines()
               if line.startswith("Size = ") and line[7:].isdigit()) > MAX_UNPACKED:
            raise FighterError("too big unpacked")
        run(["7zz", "x", "-y", f"-o{into}", str(source)])
    except (subprocess.SubprocessError, FileNotFoundError) as e:
        raise FighterError("not an archive 7-zip can read") from e


def repack(source: Path) -> zipfile.ZipFile:
    """a rar/7z on disk unpacked by 7-zip (which drops ../ paths) and zipped back up, so the zip code reads it"""
    out = tempfile.TemporaryFile()  # anonymous, gone once closed
    with tempfile.TemporaryDirectory() as tmp:
        unpacked = Path(tmp)
        unpack(source, unpacked)
        for inner in [p for p in unpacked.rglob("*") if p.suffix.lower() in (".rar", ".7z", ".zip")]:
            with contextlib.suppress(FighterError):  # bundles of characters each in their own rar
                unpack(inner, inner.with_name(inner.stem))
        with zipfile.ZipFile(out, "w") as repacked:
            for path in unpacked.rglob("*"):
                if path.is_file() and not path.is_symlink():  # a planted link could point anywhere on this machine
                    repacked.write(path, path.relative_to(unpacked).as_posix())
    out.seek(0)
    return zipfile.ZipFile(out)


def open_archive(url: str, size: int) -> zipfile.ZipFile:
    # rar/7z can't be read in ranges, so they come down whole
    try:
        return open_remote_zip(url, size)
    except (zipfile.BadZipFile, FighterError):
        if size > MAX_ARCHIVE:
            raise
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "download"
        with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=60) as response,                 source.open("wb") as file:
            shutil.copyfileobj(response, file, 1024 * 1024)
        if source.stat().st_size > MAX_ARCHIVE:
            raise FighterError("too big to download whole")
        return repack(source)


def open_local(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return repack(path)


def stage_defs(names: list[str]) -> list[PurePosixPath]:
    # a .def with a same-named .sff beside it or a folder up (version folders), that isn't a character's
    # shortcut: misses stages whose .sff is named differently, fine while packs hold plenty that aren't
    have = {n.lower() for n in names}
    return [d for d in (PurePosixPath(n) for n in names if n.lower().endswith(".def"))
            if d.stem.lower() != d.parent.name.lower() and any(
                str(folder / f"{d.stem}.sff").lower().removeprefix("./") in have for folder in (d.parent, d.parent.parent))]


def extract_stage(archive: zipfile.ZipFile, target: Path, stage: PurePosixPath) -> Path:
    members = {i.filename.replace("\\", "/").lower(): i for i in archive.infolist() if not i.is_dir()}
    if members[str(stage).lower()].file_size > 1024 * 1024:
        raise FighterError("stage .def too big")
    text = archive.read(members[str(stage).lower()]).decode("latin-1")
    lines = text.splitlines()
    section, spr_at = "", None
    for at, raw in enumerate(lines):
        line = raw.split(";", 1)[0].strip()
        if line.startswith("["):
            section = line.lower()
        elif section == "[bgdef]" and line.partition("=")[0].strip().lower() == "spr":
            spr_at = at
            break
    if spr_at is None:
        raise FighterError("not a stage")
    spr = PurePosixPath(lines[spr_at].split(";", 1)[0].partition("=")[2].strip().strip('"').replace("\\", "/"))
    # spr is relative to the .def, or to the mugen folder in older stages, the file sits beside it or a folder up
    sff = next((members[key] for folder in (stage.parent, stage.parent.parent)
                if (key := str(folder / spr.name).lower().removeprefix("./")) in members), None)
    if sff is None or not spr.name.lower().endswith(".sff"):
        raise FighterError("stage sprites not in the zip")
    if sff.file_size > MAX_UNPACKED:
        raise FighterError("too big unpacked")
    folder = target / safe_name(stage.stem)
    if folder.exists():
        raise FighterError("already have one by that name")
    folder.mkdir(parents=True)
    lines[spr_at] = f"spr = {safe_name(spr.stem)}.sff"
    (folder / f"{safe_name(stage.stem)}.def").write_text("\n".join(lines), encoding="latin-1")
    (folder / f"{safe_name(spr.stem)}.sff").write_bytes(archive.read(sff))
    return folder


def pull(key: str, url: str, size: int, target: Path, tried: set[str], rng, find, extract) -> Path | None:
    try:
        archive = open_archive(url, size)
    except (zipfile.BadZipFile, FighterError) as e:
        tried.add(key)
        raise FighterError(f"can't open it: {e}") from e
    return take(archive, key, target, tried, rng, find, extract)


def take(archive: zipfile.ZipFile, key: str, target: Path, tried: set[str], rng, find, extract) -> Path | None:
    found = [r for r in find([i.filename.replace("\\", "/") for i in archive.infolist()]) if f"{key}/{r}" not in tried]
    if not found:
        archive.close()
        tried.add(key)
        return None
    pick = rng.choice(found)
    tried.add(f"{key}/{pick}")
    with archive:
        return extract(archive, target, pick)


def make_room(target: Path) -> None:
    folders = sorted((f for f in target.iterdir() if f.is_dir()), key=lambda f: f.stat().st_mtime)
    for old in folders[:max(0, len(folders) - MAX_ROSTER + 1)]:
        shutil.rmtree(old, ignore_errors=True)


def usable_fighter(folder: Path) -> bool:
    from utils.games.fight import char_def  # here so this module imports without the engine bits
    return (main := char_def(folder)) is not None and has_own_art(main)


HOSTED = re.compile(r"""https?://(?:www\.)?(?:mediafire\.com/file/[^"'<>\s]+|drive\.google\.com/file/d/[\w-]+"""
                    r"""|dropbox\.com/(?:scl/fi|s)/[^"'<>\s?]+\.(?:zip|rar|7z)(?:\?[^"'<>\s\\]*)?|[^"'<>\s]+\.(?:zip|rar|7z)(?=["'<>\s]))""", re.IGNORECASE)
LINK = re.compile(r"""href=["']([^"'<>\s#]+)""", re.IGNORECASE)
# pages only, a crawl has no use for images, scripts or feeds
NOT_PAGE = re.compile(r"\.(?!html?$|php$|aspx?$)\w{1,5}$|/feeds?/|/wp-json/|/(?:login|register|signin|signup)\b",
                      re.IGNORECASE)
MAX_FRONTIER = 5000
CRAWL = ".crawl.json"
MEDIAFIRE_DIRECT = re.compile(r"""href=["'](https://download\d*\.mediafire\.com/[^"']+)["']""")
DRIVE_ID = re.compile(r"drive\.google\.com/file/d/([\w-]+)")
FEED_PAGE = 50
FEED_ITEM = re.compile(r"<item>.*?<link>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)", re.DOTALL)
POST_BODY = re.compile(r"""data-role=["']commentContent["']""")
POST_END = re.compile(r"""data-role=["'](?:memberSignature|reactionBlurb|commentControls)["']|</article>""")
POST_LINK = re.compile(r"/topic/|/threads?/|showthread|viewtopic|/\d{4}/\d{2}/|/p/|\.html$", re.IGNORECASE)


CHROME = re.compile(r"<(nav|header|footer|aside)\b.*?</\1>", re.IGNORECASE | re.DOTALL)
ACTION = re.compile(r"[?&](?:amp;)?do=")


def first_post(page: str) -> str | None:
    if (start := POST_BODY.search(page)) is None:
        return None
    end = POST_END.search(page, start.end())
    return page[start.start():end.start() if end else None]


async def get_text(session: aiohttp.ClientSession, url: str, retries: int = 2) -> str:
    for attempt in range(retries + 1):
        async with session.get(url) as response:
            if response.status >= 500 and attempt < retries:
                await asyncio.sleep(2 * (attempt + 1))
                continue
            response.raise_for_status()
            return await response.text(errors="ignore")
    raise AssertionError("unreachable")


async def sized(session: aiohttp.ClientSession, url: str) -> tuple[str, int]:
    # a one byte range, so a server that can't do ranges fails here rather than half way through a pack
    async with session.get(url, headers={"Range": "bytes=0-0"}) as response:
        response.raise_for_status()
        total = response.headers.get("Content-Range", "").rpartition("/")[2]
        if response.status == 206 and total.isdigit():
            return str(response.url), int(total)
        if response.content_type.startswith("text/"):
            raise FighterError(f"got a page, not a file: {url}")
        if response.content_length is None or response.content_length > MAX_ARCHIVE:
            raise FighterError("server can't do ranges and it's too big to download whole")
        return str(response.url), response.content_length


def same_page(url: str) -> str:
    # www. and bare domains are the same page, half a site's links use each
    parts = urlparse(url)
    return parts._replace(netloc=parts.netloc.lower().removeprefix("www.")).geturl()


def matcher(term: str):
    """whether a name or url has every word of term in it, ignoring case, spaces and punctuation"""
    words = re.findall(r"[a-z0-9]+", term.lower())
    return lambda text: all(w in re.sub(r"[^a-z0-9]", "", unquote_plus(str(text)).lower()) for w in words)


def choose(options: list, rng, want=None):
    return rng.choice([o for o in options if want(o)] or options if want else options)


class Crawl:
    """pages still to visit, grown from every page read: links on the same site, and links to any site with
    mugen in its name, so the roster spreads past the seed links. kept in target across fights"""

    def __init__(self, target: Path):
        self.path = target / CRAWL
        try:
            state = json.loads(self.path.read_text())
        except (OSError, ValueError):
            state = {}
        self.frontier: set[str] = {u for u in state.get("frontier", []) if not ACTION.search(u)}
        self.seen: set[str] = set(state.get("seen", []))

    def visit(self, url: str, page: str) -> list[str]:
        """notes the page as read and queues its links, returns the ones not visited yet"""
        url = same_page(url)
        self.seen.add(url)
        self.frontier.discard(url)
        host, new = urlparse(url).netloc, []
        for raw in LINK.findall(page):
            link = same_page(urljoin(url, raw))
            parts = urlparse(link)
            if (parts.scheme in ("http", "https") and link not in self.seen and not NOT_PAGE.search(parts.path)
                    and not ACTION.search(link)
                    and (parts.netloc == host or "mugen" in parts.netloc) and not HOSTED.fullmatch(link)):
                self.frontier.add(link)
                new.append(link)
        return list(dict.fromkeys(new))

    def pick(self, seeds: list[str], rng) -> str:
        if self.frontier and rng.random() < 0.25:
            return rng.choice(sorted(self.frontier))
        return rng.choice(seeds)

    def save(self) -> None:
        frontier = sorted(self.frontier)
        if len(frontier) > MAX_FRONTIER:
            frontier = random.sample(frontier, MAX_FRONTIER)
        self.path.write_text(json.dumps({"frontier": frontier, "seen": sorted(self.seen)[-50000:]}))


class Downloader:
    """seeds: archive.org searches or items, mediafire/drive files, .zip/.rar/.7z urls, or web pages to start
    crawling from"""

    def __init__(self, links: list[str], find, extract, usable=lambda _: True):
        self.links, self.find, self.extract, self.usable = links, find, extract, usable

    async def zips(self, session: aiohttp.ClientSession, link: str, tried: set[str], rng,
                   crawl: Crawl, hops: int = 3, want=None) -> list[tuple[str, str, int]]:
        """(tried key, url, size) of the untried archives one link leads to. want prefers matching names"""
        url = urlparse(link)
        if url.netloc.endswith("archive.org"):
            return await self.archive_zips(session, url, tried, rng, want)
        if url.path.startswith("/feeds/posts"):
            return await self.feed_zips(session, url, tried, rng, crawl, want)
        if link in tried:
            return []
        if drive := DRIVE_ID.search(link):
            direct = f"https://drive.usercontent.google.com/download?id={drive[1]}&export=download&confirm=t"
            return [(link, *await sized(session, direct))]
        if url.netloc.endswith("dropbox.com"):
            direct = re.sub(r"([?&])dl=0", r"\1dl=1", unescape(link))
            if not re.search(r"[?&]dl=1", direct):
                direct += ("&" if "?" in direct else "?") + "dl=1"
            return [(link, *await sized(session, direct))]
        if url.netloc.endswith("mediafire.com"):
            if not (direct := MEDIAFIRE_DIRECT.search(await get_text(session, link))):
                tried.add(link)  # taken down
                return []
            return [(link, *await sized(session, direct[1]))]
        if url.path.lower().endswith((".zip", ".rar", ".7z")):
            return [(link, *await sized(session, link))]
        page = await get_text(session, link)
        if FEED_ITEM.search(page):
            items = [i for i in dict.fromkeys(same_page(urljoin(link, unescape(i)).split("?")[0])
                                              for i in FEED_ITEM.findall(page)) if i not in tried]
            if not items or not hops:
                return []
            return await self.zips(session, choose(items, rng, want), tried, rng, crawl, hops - 1, want)
        # any other page: its links go on the crawl, its downloads get tried now
        chrome = "".join(m.group(0) for m in CHROME.finditer(page))
        site_wide = set(HOSTED.findall(chrome)) | {same_page(urljoin(link, unescape(r))) for r in LINK.findall(chrome)}
        page = CHROME.sub("", page)
        found = [u for u in crawl.visit(link, page) if not ACTION.search(u) and u not in site_wide]
        if (post := first_post(page)) is not None:
            page = post
            found = [u for u in dict.fromkeys(same_page(urljoin(link, unescape(r))) for r in LINK.findall(post))
                     if urlparse(u).scheme in ("http", "https") and not NOT_PAGE.search(urlparse(u).path)
                     and u not in crawl.seen and not HOSTED.fullmatch(u) and not ACTION.search(u)
                     and u not in site_wide] or found
        options = [unescape(h) for h in dict.fromkeys(HOSTED.findall(page))
                   if h not in site_wide and h not in tried and unescape(h) not in tried]
        if not options:
            if post is not None:
                tried.add(link)
            # a listing page links its posts, which hold the downloads
            if not hops or not found:
                return []
            pick = choose(found, rng, want or (lambda u: bool(POST_LINK.search(u))))
            return await self.zips(session, pick, tried, rng, crawl, hops - 1, want)
        return await self.zips(session, choose(options, rng, want), tried, rng, crawl, want=want)  # a file, never a page

    async def feed_zips(self, session: aiohttp.ClientSession, url, tried: set[str], rng, crawl: Crawl,
                        want=None) -> list[tuple[str, str, int]]:
        params = {k: v[0] for k, v in parse_qs(url.query).items()} | {"alt": "json"}
        base = url._replace(query="").geturl()
        start = 1
        if "q" not in params:
            feed = (await get_json(session, base, **params, **{"max-results": 0}))["feed"]
            start = rng.randint(1, max(1, int(feed["openSearch$totalResults"]["$t"]) - FEED_PAGE + 1))
        feed = (await get_json(session, base, **params, **{"start-index": start, "max-results": FEED_PAGE}))["feed"]
        posts = [(e["title"]["$t"], links) for e in feed.get("entry", [])
                 if (links := [h for h in dict.fromkeys(HOSTED.findall(e.get("content", {}).get("$t", "")))
                               if h not in tried])]
        if not posts:
            return []
        title, links = choose(posts, rng, lambda p: not p[0].lower().endswith("- game") and (want is None or want(p[0])))
        return await self.zips(session, rng.choice(links), tried, rng, crawl, want=want)

    async def archive_zips(self, session: aiohttp.ClientSession, url, tried: set[str], rng,
                           want=None) -> list[tuple[str, str, int]]:
        parts = [part for part in url.path.split("/") if part]
        if len(parts) > 1 and parts[0] in ("details", "download"):
            item = parts[1]
        else:
            query = (parse_qs(url.query).get("query") or parse_qs(url.query).get("q") or [""])[0]
            if not query:
                raise FighterError(f"no search in {url.geturl()}")
            if "mediatype" not in query:
                query = f"({query}) AND mediatype:software"  # skips videos and pages of the same name
            found = await get_json(session, SEARCH, q=query, **{"fl[]": "identifier"}, rows=5000, output="json")
            items = [d["identifier"] for d in found["response"]["docs"] if d["identifier"] not in tried]
            if not items:
                return []
            item = choose(items, rng, want)
        files = (await get_json(session, METADATA.format(quote(item)))).get("files", [])
        zips = [(f"{item}/{f['name']}", DOWNLOAD.format(quote(item), quote(f["name"])), int(f["size"]))
                for f in files if f"{item}/{f['name']}" not in tried and (f["name"].lower().endswith(".zip") or (
                    f["name"].lower().endswith((".rar", ".7z")) and int(f["size"]) <= MAX_ARCHIVE))]
        if not zips:
            tried.add(item)  # rar/7z only or used up, never look again
        return zips

    async def fetch(self, target: Path, rng=random, attempts: int = 8) -> Path | None:
        if not self.links:
            return None
        target.mkdir(parents=True, exist_ok=True)
        make_room(target)
        tried, crawl = load_tried(target), Crawl(target)
        timeout = aiohttp.ClientTimeout(total=120)
        async with aiohttp.ClientSession(headers=HEADERS, timeout=timeout) as session:
            for _ in range(attempts):
                try:
                    if not (zips := await self.zips(session, crawl.pick(self.links, rng), tried, rng, crawl)):
                        continue
                    key, url, size = rng.choice(zips)
                    folder = await asyncio.to_thread(pull, key, url, size, target, tried, rng, self.find, self.extract)
                    if folder is None:
                        continue
                    if self.usable(folder):
                        return folder
                    logging.warning("fetched %s but the engine can't use it", folder)
                    shutil.rmtree(folder, ignore_errors=True)  # extracted but nothing the engine can load
                except FETCH_ERRORS as e:
                    logging.warning("fetch into %s failed: %s: %s", target, type(e).__name__, e)
                    continue
                finally:
                    save_tried(target, tried)
                    crawl.save()
        logging.warning("fetch into %s got nothing usable in %d tries", target, attempts)
        return None

    async def search(self, target: Path, term: str, rng=random, attempts: int = 8) -> Path:
        """the first one found whose folder in its archive matches term, from mugendb and archive.org searches.
        raises FighterError saying why not"""
        want, q = matcher(term), quote_plus(term)
        links = [f"https://www.mugendb.com/feeds/posts/default?q={q}", f"https://archive.org/search?query=mugen+{q}"]
        find = lambda names: [r for r in self.find(names) if want(r)]  # noqa: E731
        # a pack without a match isn't used up for the random downloads, so this one keeps its own list
        tried, crawl, last = set(), Crawl(target), f"found nothing called {term}"
        target.mkdir(parents=True, exist_ok=True)
        async with aiohttp.ClientSession(headers=HEADERS, timeout=aiohttp.ClientTimeout(total=120)) as session:
            for attempt in range(attempts):
                try:
                    if not (zips := await self.zips(session, links[attempt % 2], tried, rng, crawl, want=want)):
                        continue
                    key, url, size = choose(zips, rng, lambda z: want(z[0]))
                    folder = await asyncio.to_thread(pull, key, url, size, target, tried, rng, find, self.extract)
                    if folder is None:
                        last = f"found downloads, but nothing called {term} in them"
                    elif self.usable(folder):
                        return folder
                    else:
                        shutil.rmtree(folder, ignore_errors=True)
                        last = f"found a {term}, but the engine couldn't load it"
                except FETCH_ERRORS as e:
                    last = str(e) or type(e).__name__
                finally:
                    crawl.save()
        raise FighterError(last)

    async def add(self, target: Path, link: str | None = None, file: Path | None = None, rng=random) -> Path:
        """one from a link or an archive on disk, added by hand. raises FighterError saying why not"""
        target.mkdir(parents=True, exist_ok=True)
        tried = set()  # asked for by hand, so even something tried before gets another go
        try:
            if file is not None:
                folder = await asyncio.to_thread(
                    lambda: take(open_local(file), f"upload/{file.name}", target, tried, rng, self.find, self.extract))
            else:
                assert link is not None
                crawl = Crawl(target)
                async with aiohttp.ClientSession(headers=HEADERS, timeout=aiohttp.ClientTimeout(total=120)) as session:
                    zips = await self.zips(session, link, tried, rng, crawl)
                crawl.save()
                if not zips:
                    raise FighterError("found nothing to download there")
                key, url, size = rng.choice(zips)
                folder = await asyncio.to_thread(pull, key, url, size, target, tried, rng, self.find, self.extract)
        except FighterError:
            raise
        except FETCH_ERRORS as e:
            raise FighterError(str(e) or type(e).__name__) from e
        finally:
            save_tried(target, load_tried(target) | tried)  # so the random downloads don't fetch it again
        if folder is None:
            raise FighterError("nothing in it looks like one")
        if not self.usable(folder):
            shutil.rmtree(folder, ignore_errors=True)
            raise FighterError("the engine couldn't load it, it needs files that aren't in it")
        return folder
