import asyncio
import random

import aiohttp

import utils.economy.trivia as trivia
from utils.economy.trivia import parse, REWARDS


def test_parse_decodes_and_shuffles():
    result = {"type": "multiple", "difficulty": "easy", "category": "General%20Knowledge",
              "question": "Who%20said%20%22hi%22%3F", "correct_answer": "Friedrich%20Nietzsche",
              "incorrect_answers": ["%20G.%20Gordon%20Liddy", "Kelly%20Clarkson", "Christopher%20Hitchens"]}
    question = parse(result, random.Random(0))
    assert question.text == 'Who said "hi"?' and question.category == "General Knowledge"
    assert question.answers[question.correct] == "Friedrich Nietzsche"
    assert "G. Gordon Liddy" in question.answers  # stray spaces stripped
    # the right answer isn't always in the same spot
    spots = {parse(result, random.Random(seed)).correct for seed in range(20)}
    assert len(spots) > 1
    assert set(REWARDS) == {"easy", "medium", "hard"}


def fetch_with(data=None, error=None, **kwargs):
    sent = {}

    class Response:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            pass
        async def json(self, content_type=None):
            return data

    class Session:
        def __init__(self, **_):
            pass
        async def __aenter__(self):
            if error:
                raise error
            return self
        async def __aexit__(self, *_):
            pass
        def get(self, url, params):
            sent.update(params)
            return Response()

    real = trivia.aiohttp.ClientSession
    trivia.aiohttp.ClientSession = Session
    try:
        return asyncio.run(trivia.fetch_question(**kwargs)), sent
    finally:
        trivia.aiohttp.ClientSession = real


def raises_trivia_error(**kwargs):
    try:
        fetch_with(**kwargs)
    except trivia.TriviaError as e:
        return str(e)
    raise AssertionError("no TriviaError")


def test_fetch_question():
    result = {"difficulty": "hard", "category": "Maths", "question": "1%2B1%3F",
              "correct_answer": "2", "incorrect_answers": ["3", "4", "5"]}
    question, sent = fetch_with({"response_code": 0, "results": [result]}, category=19, difficulty="hard")
    assert question.text == "1+1?" and question.answers[question.correct] == "2"
    assert sent["category"] == "19" and sent["difficulty"] == "hard"
    _, sent = fetch_with({"response_code": 0, "results": [result]})
    assert "category" not in sent and "difficulty" not in sent


def test_fetch_question_errors():
    assert "try again" in raises_trivia_error(data={"response_code": 5, "results": []})
    assert "didn't send" in raises_trivia_error(data={"response_code": 1, "results": []})
    assert "didn't send" in raises_trivia_error(data={"response_code": 0, "results": []})
    assert "reach" in raises_trivia_error(error=aiohttp.ClientConnectionError())
    assert "reach" in raises_trivia_error(error=TimeoutError())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
