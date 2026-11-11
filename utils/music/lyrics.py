import re

import aiohttp

from database import database

API_URL = "https://lrclib.net/api/search"
LYRICS_CACHE_SECONDS = 7 * 24 * 60 * 60
# youtube titles carry junk like (Official Video) or [Lyrics]
BRACKETS = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")
CHANNEL_SUFFIX = re.compile(r"\s*(- Topic|VEVO)$", re.IGNORECASE)


def search_query(title: str, author: str) -> str:
    title = BRACKETS.sub("", title).split("|")[0].strip()
    # "Artist - Song" titles already name the artist
    if " - " in title:
        return title
    return f"{CHANNEL_SUFFIX.sub('', author).strip()} {title}".strip()


async def fetch_lyrics(query: str) -> tuple[str, str, str] | None:
    # (song, artist, lyrics) of the best match that has lyrics
    found = await database.cache.json(f"lyrics:{query.lower()}", LYRICS_CACHE_SECONDS, lambda: _search(query))
    return (found[0], found[1], found[2]) if found else None


async def _search(query: str) -> list[str] | None:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(API_URL, params={"q": query}) as response:
            if response.status != 200:
                return None
            results = await response.json()
    for result in results:
        if result.get("plainLyrics"):
            return [result["trackName"], result["artistName"], result["plainLyrics"]]
    return None
