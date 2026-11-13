import asyncio
import random
import re

import aiohttp

from utils.economy.trivia import Question
# NOTE: wikimedia blocks browser user agents from scripts, needs one w/ contact info
USER_AGENT = "societybot/1.0 (https://github.com/0x9u/societybot)"

SUMMARY_API = "https://en.wikipedia.org/api/rest_v1/page/random/summary"
RANDOM_API = "https://en.wikipedia.org/w/api.php"
TIMEOUT = aiohttp.ClientTimeout(total=15)
MIN_EXTRACT = 120
MAX_QUOTE = 500
BLANK = "▇▇▇"
# short words like "of" or "the" would blank half the quote
MIN_REDACT_LENGTH = 3
DISAMBIGUATION = re.compile(r"\s*\([^)]*\)$")


class WikiguessError(Exception):
    pass


def redact(text: str, title: str) -> str:
    # hide the title and each word in it, "John Smith (footballer)" hides "John" and "Smith"
    name = DISAMBIGUATION.sub("", title)
    words = sorted({name, *(w for w in re.findall(r"[\w'-]+", name) if len(w) >= MIN_REDACT_LENGTH)},
                   key=len, reverse=True)
    for word in words:
        text = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", BLANK, text, flags=re.IGNORECASE)
    return text


def make_question(title: str, extract: str, decoys: list[str], rng=random) -> Question:
    answers = [title, *decoys[:3]]
    rng.shuffle(answers)
    quote = redact(extract, title)
    if len(quote) > MAX_QUOTE:
        quote = quote[:MAX_QUOTE].rsplit(" ", 1)[0] + "…"
    return Question(quote, "Wikipedia", "medium", tuple(answers), answers.index(title))


async def fetch_question(rng=random, tries: int = 5) -> tuple[Question, str]:
    # (question, link to the article)
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT) as session:
            for _ in range(tries):
                async with session.get(SUMMARY_API) as response:
                    article = await response.json() if response.status == 200 else {}
                extract = article.get("extract", "")
                # disambiguation pages and stubs make bad quotes
                if article.get("type") != "standard" or len(extract) < MIN_EXTRACT:
                    continue
                params = {"action": "query", "format": "json", "list": "random", "rnnamespace": "0", "rnlimit": "3"}
                async with session.get(RANDOM_API, params=params) as response:
                    decoys = [r["title"] for r in (await response.json())["query"]["random"]]
                decoys = [d for d in decoys if d != article["title"]]
                if len(decoys) == 3:
                    link = article.get("content_urls", {}).get("desktop", {}).get("page", "")
                    return make_question(article["title"], extract, decoys, rng), link
    except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, ValueError):
        raise WikiguessError("Couldn't reach Wikipedia, try again in a bit.")
    raise WikiguessError("Couldn't find a good article, try again.")
