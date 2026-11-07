import re

import aiohttp

API_URL = "https://lrclib.net/api/search"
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
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(API_URL, params={"q": query}) as response:
            if response.status != 200:
                return None
            results = await response.json()
    for result in results:
        if result.get("plainLyrics"):
            return result["trackName"], result["artistName"], result["plainLyrics"]
    return None
