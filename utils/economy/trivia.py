import random
from dataclasses import dataclass
from urllib.parse import unquote

import aiohttp
from config import config

# open trivia database, free and keyless, ~1 request per 5s per ip
API_URL = "https://opentdb.com/api.php"
REWARDS = config.economy.trivia_rewards
CATEGORIES = {
    "General Knowledge": 9, "Books": 10, "Film": 11, "Music": 12, "Television": 14, "Video Games": 15,
    "Science & Nature": 17, "Computers": 18, "Maths": 19, "Mythology": 20, "Sports": 21, "Geography": 22,
    "History": 23, "Animals": 27, "Anime & Manga": 31,
}

class TriviaError(Exception):
    pass


@dataclass(frozen=True)
class Question:
    text: str
    category: str
    difficulty: str
    answers: tuple[str, ...]
    correct: int  # index into answers

def parse(result: dict, rng=random) -> Question:
    answers = [unquote(a).strip() for a in [result["correct_answer"], *result["incorrect_answers"]]]
    correct = answers[0]
    rng.shuffle(answers)
    return Question(unquote(result["question"]).strip(), unquote(result["category"]), result["difficulty"],
                    tuple(answers), answers.index(correct))

async def fetch_question(category: int | None = None, difficulty: str | None = None) -> Question:
    params = {"amount": "1", "type": "multiple", "encode": "url3986"}
    if category:
        params["category"] = str(category)
    if difficulty:
        params["difficulty"] = difficulty
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(API_URL, params=params) as resp:
                data = await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as e:  # ValueError is an html error page
        raise TriviaError("couldn't reach the trivia api, try again later") from e
    # 5 is their rate limit
    if data.get("response_code") == 5:
        raise TriviaError("too many trivia questions at once, try again in a few secs")
    if data.get("response_code") != 0 or not data.get("results"):
        raise TriviaError("trivia api didn't send a question, try again")
    return parse(data["results"][0])
