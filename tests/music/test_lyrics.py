import asyncio

import utils.music.lyrics as lyrics
from utils.music.lyrics import search_query, fetch_lyrics


def test_search_query():
    assert search_query("Rick Astley - Never Gonna Give You Up (Official Video) [4K]", "Rick Astley") \
        == "Rick Astley - Never Gonna Give You Up"
    assert search_query("Bad Guy | Lyrics", "Billie Eilish - Topic") == "Billie Eilish Bad Guy"
    assert search_query("Blinding Lights", "TheWeekndVEVO") == "TheWeeknd Blinding Lights"


def fetch_with(status, results):
    class Response:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            pass
        async def json(self):
            return results
    Response.status = status

    class Session:
        def __init__(self, **_):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            pass
        def get(self, url, params):
            assert params == {"q": "song"}
            return Response()

    real = lyrics.aiohttp.ClientSession
    lyrics.aiohttp.ClientSession = Session
    try:
        return asyncio.run(fetch_lyrics("song"))
    finally:
        lyrics.aiohttp.ClientSession = real


def test_fetch_lyrics_picks_first_with_lyrics():
    results = [{"trackName": "A", "artistName": "X", "plainLyrics": None},
               {"trackName": "B", "artistName": "Y", "plainLyrics": "la la"},
               {"trackName": "C", "artistName": "Z", "plainLyrics": "other"}]
    assert fetch_with(200, results) == ("B", "Y", "la la")


def test_fetch_lyrics_is_saved_for_the_same_song():
    assert fetch_with(200, [{"trackName": "B", "artistName": "Y", "plainLyrics": "la la"}]) == ("B", "Y", "la la")
    assert fetch_with(500, []) == ("B", "Y", "la la")


def test_fetch_lyrics_none_on_error_or_no_lyrics():
    assert fetch_with(404, []) is None
    assert fetch_with(200, [{"trackName": "A", "artistName": "X", "plainLyrics": ""}]) is None
    assert fetch_with(200, []) is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
