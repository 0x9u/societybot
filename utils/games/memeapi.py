"""Memes from memegen.link (github.com/jacebrowning/memegen), its whole template library behind one command."""
from urllib.parse import quote

import aiohttp

API = "https://api.memegen.link"
TEMPLATES_SECONDS = 24 * 60 * 60

# memegen.link's URL escapes, doubled _ and - first since single ones mean a space
ESCAPES = [("_", "__"), ("-", "--"), (" ", "_"), ("?", "~q"), ("&", "~a"), ("%", "~p"), ("#", "~h"),
           ("/", "~s"), ("\\", "~b"), ("<", "~l"), (">", "~g"), ('"', "''"), ("\n", "~n")]


def escape(line: str) -> str:
    line = line.strip()
    if not line:
        return "_"  # a lone underscore is an empty line
    for raw, escaped in ESCAPES:
        line = line.replace(raw, escaped)
    return quote(line, safe="_-~'")


def image_url(template_id: str, text: str, lines: int) -> str:
    """text is split on | into the template's lines, extra parts join the last line"""
    parts = text.split("|", max(lines - 1, 0)) if lines else [text]
    return f"{API}/images/{quote(template_id, safe='')}/" + "/".join(escape(p) for p in parts) + ".png"


async def fetch_templates() -> list[dict]:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session, \
            session.get(f"{API}/templates/") as response:
        response.raise_for_status()
        return [{"id": t["id"], "name": t["name"], "lines": t["lines"], "keywords": t.get("keywords", [])}
                for t in await response.json()]


async def fetch_image(url: str) -> bytes | None:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session, session.get(url) as response:
        return await response.read() if response.status == 200 else None


def matching(templates: list[dict], current: str) -> list[dict]:
    wanted = current.lower().strip()
    return [t for t in templates if wanted in t["id"].lower() or wanted in t["name"].lower()
            or any(wanted in k.lower() for k in t["keywords"])]
